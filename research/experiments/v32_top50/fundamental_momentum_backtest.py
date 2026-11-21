"""基于 SEC 历史申报与嘉信日线的点时因子研究回测。"""

from __future__ import annotations

import csv
import json
import math
import re
import sys
import zipfile
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np
from sklearn.ensemble import HistGradientBoostingRegressor
from sklearn.linear_model import Ridge

ROOT = Path(__file__).resolve().parents[3]
RESEARCH = ROOT / "research"
RESULTS = RESEARCH / "results"
ARCHIVE = ROOT / "data_clean" / "pre2025" / "companyfacts.zip"
TICKERS_FILE = RESEARCH / "data" / "intelligence" / "cache" / "company_tickers.json"
UNIVERSE_FILE = ROOT / "data_clean" / "pre2025" / "schwab_all_stocks" / "current_stock_universe.csv"
OUTPUT = Path(__file__).resolve().parent / "development_results.json"

sys.path.insert(0, str(Path(__file__).resolve().parent))
import us_largecap_model as base
import schwab_costs


BASE_FUNDAMENTAL_FEATURES = ("revenue_growth", "operating_margin", "fcf_margin", "roa")
FEATURES = BASE_FUNDAMENTAL_FEATURES + ("revenue_growth_acceleration", "momentum_12_1")
FUNDAMENTAL_FEATURES = FEATURES[:-1]
MAX_POSITIONS = 50
MAX_WEIGHT = 0.0199
DAILY_WEIGHT_CAP = 0.0199
REBALANCE_COSTS_BPS = (5, 10)
TRAINING_MIN_MONTHS = 18
RIDGE_ALPHA = 50.0
DYNAMIC_IC_WINDOW = 36
DYNAMIC_IC_MIN_MONTHS = 24
DYNAMIC_FACTOR_GROUPS = {
    "quality": (
        "operating_margin", "fcf_margin", "roa", "gross_profitability",
        "operating_profitability_asset", "operating_cash_flow_asset", "free_cash_flow_asset",
    ),
    "growth": (
        "revenue_growth", "revenue_growth_acceleration", "net_income_growth",
        "net_income_change_asset",
    ),
    "investment": ("low_asset_growth",),
    "momentum": ("momentum_12_1",),
}
PRIMARY_STRATEGY = "fundamental_momentum"
SCHWAB_FEE_STRATEGIES = frozenset((
    PRIMARY_STRATEGY, "fundamental_momentum_buffer", "factor_ic_groups_dynamic",
))
INITIAL_CAPITAL_USD = 100_000.0
MIN_SHARE_PRICE = 5.0
MIN_AVERAGE_DOLLAR_VOLUME = 5_000_000.0
MAX_UNVERIFIED_QUOTE_GAP_SESSIONS = 5
EXTREME_PRICE_RATIO = 11.0
MAX_SEC_FILING_DATE = date(2023, 12, 31)
HISTORY_START = date(2016, 10, 31)
WINDOWS = {
    "开发期一": (date(2017, 10, 31), date(2020, 12, 31)),
    "开发期二": (date(2021, 1, 1), date(2023, 12, 31)),
}

TAG_ALIASES = {
    "revenue": (
        "RevenueFromContractWithCustomerExcludingAssessedTax",
        "Revenues",
        "SalesRevenueNet",
        "RevenueFromContractWithCustomerIncludingAssessedTax",
        "SalesRevenueGoodsNet",
    ),
    "operating_income": ("OperatingIncomeLoss",),
    "net_income": ("NetIncomeLoss", "ProfitLoss"),
    "operating_cash_flow": (
        "NetCashProvidedByUsedInOperatingActivities",
        "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations",
    ),
    "capex": (
        "PaymentsToAcquirePropertyPlantAndEquipment",
        "PaymentsToAcquireProductiveAssets",
    ),
    "gross_profit": ("GrossProfit",),
    "assets": ("Assets",),
}


def _read_ticker_map() -> dict[str, int]:
    sec_rows = json.loads(TICKERS_FILE.read_text(encoding="utf-8"))
    rows = sec_rows.values() if isinstance(sec_rows, dict) else sec_rows
    ticker_to_cik = {}
    for row in rows:
        ticker = str(row.get("ticker") or "").strip().upper()
        if ticker:
            ticker_to_cik.setdefault(ticker, int(row["cik_str"]))
    with UNIVERSE_FILE.open("r", newline="", encoding="utf-8-sig") as handle:
        for row in csv.DictReader(handle):
            for key in ("symbol", "schwab_symbol"):
                ticker = str(row.get(key) or "").strip().upper()
                if ticker and ticker in ticker_to_cik:
                    ticker_to_cik.setdefault(str(row.get("symbol") or "").strip().upper(), ticker_to_cik[ticker])
    return ticker_to_cik


def _eligible_stock_symbols() -> set[str]:
    excluded_security_types = re.compile(
        r"\b(?:ETF|ETN|fund|warrant|rights?|preferred|preference|notes?|debenture|bonds?)\b|"
        r"exchange[- ]traded fund|\bunits?\b",
        re.IGNORECASE,
    )
    with UNIVERSE_FILE.open("r", newline="", encoding="utf-8-sig") as handle:
        return {
            str(row.get("symbol") or "").strip().upper()
            for row in csv.DictReader(handle)
            if row.get("symbol")
            and not excluded_security_types.search(str(row.get("security_name") or ""))
        }


def _best_observations(facts: dict, aliases: tuple[str, ...], unit: str = "USD") -> list[dict]:
    selected = {}
    for tag in aliases:
        units = (facts.get(tag) or {}).get("units") or {}
        observations = units.get(unit) or []
        for row in observations:
            try:
                filed = date.fromisoformat(row["filed"])
            except (KeyError, TypeError, ValueError):
                continue
            if filed > MAX_SEC_FILING_DATE:
                continue
            try:
                end = date.fromisoformat(row["end"])
                if end > MAX_SEC_FILING_DATE:
                    continue
                start = date.fromisoformat(row["start"]) if row.get("start") else None
                value = float(row["val"])
            except (KeyError, TypeError, ValueError):
                continue
            if not math.isfinite(value):
                continue
            form = str(row.get("form") or "")
            key = (start, end, filed, form)
            if key not in selected:
                selected[key] = {
                    "start": start,
                    "end": end,
                    "filed": filed,
                    "days": (end - start).days if start else 0,
                    "form": form,
                    "value": value,
                }
    return sorted(
        selected.values(),
        key=lambda row: (row["end"], row["filed"], row["form"]),
    )


def _periods(rows: list[dict]) -> tuple[list[dict], list[dict], list[dict]]:
    annual, ytd, instant = [], [], []
    for row in rows:
        form = row["form"]
        if row["start"] is None:
            instant.append(row)
        elif (form.startswith("10-K") or form in {"20-F", "40-F"}) and 320 <= row["days"] <= 410:
            annual.append(row)
        elif form.startswith("10-Q") and 35 <= row["days"] <= 305:
            ytd.append(row)
    return annual, ytd, instant


def _latest_by_end(rows: list[dict], as_of: date) -> dict[date, dict]:
    latest = {}
    for row in rows:
        if row["filed"] < as_of and row["end"] <= as_of:
            current = latest.get(row["end"])
            if current is None or row["filed"] > current["filed"]:
                latest[row["end"]] = row
    return latest


def _ttm(rows: list[dict], as_of: date) -> tuple[float | None, date | None, list[dict]]:
    annual_rows, ytd_rows, _ = _periods(rows)
    annual = _latest_by_end(annual_rows, as_of)
    ytd = [row for row in ytd_rows if row["filed"] < as_of and row["end"] <= as_of]
    if not annual:
        return None, None, []
    latest_annual = max(annual.values(), key=lambda row: row["end"])
    if not ytd:
        return latest_annual["value"], latest_annual["end"], [latest_annual]

    latest_ytd_end = max(row["end"] for row in ytd)
    latest_ytd = max(
        (row for row in ytd if row["end"] == latest_ytd_end),
        key=lambda row: (row["days"], row["filed"]),
    )
    if latest_annual["end"] >= latest_ytd["end"]:
        return latest_annual["value"], latest_annual["end"], [latest_annual]

    annual_matches = [
        row for row in annual.values()
        if abs((latest_ytd["start"] - row["end"]).days) <= 14
    ]
    prior_ytd = [
        row for row in ytd
        if row["end"] < latest_ytd["end"]
        and abs((latest_ytd["end"] - row["end"]).days - 365) <= 21
        and abs((latest_ytd["start"] - row["start"]).days - 365) <= 21
        and abs(latest_ytd["days"] - row["days"]) <= 21
    ]
    if not annual_matches or not prior_ytd:
        return latest_annual["value"], latest_annual["end"], [latest_annual]
    annual_match = max(annual_matches, key=lambda row: row["end"])
    prior_match = max(prior_ytd, key=lambda row: (row["filed"], -abs((latest_ytd["end"] - row["end"]).days - 365)))
    value = annual_match["value"] + latest_ytd["value"] - prior_match["value"]
    if not math.isfinite(value):
        return None, None, []
    return value, latest_ytd["end"], [annual_match, latest_ytd, prior_match]


def _annual_growth(rows: list[dict], as_of: date) -> float | None:
    annual, _ytd, _instant = _periods(rows)
    periods = _latest_by_end(annual, as_of)
    ordered = sorted(periods.values(), key=lambda row: row["end"])
    if len(ordered) < 2 or ordered[-2]["value"] <= 0:
        return None
    return ordered[-1]["value"] / ordered[-2]["value"] - 1.0


def _ttm_growth(rows: list[dict], as_of: date) -> float | None:
    current, current_end, _ = _ttm(rows, as_of)
    prior, prior_end, _ = _ttm(rows, as_of - timedelta(days=365))
    if (current is not None and prior is not None and prior > 0
            and current_end and prior_end
            and abs((current_end - prior_end).days - 365) <= 45):
        return current / prior - 1.0
    return _annual_growth(rows, as_of)


def _latest_instant(rows: list[dict], as_of: date) -> float | None:
    _annual, _ytd, instant = _periods(rows)
    available = [row for row in instant if row["filed"] < as_of and row["end"] <= as_of]
    if not available:
        return None
    return max(available, key=lambda row: (row["end"], row["filed"]))["value"]


def _latest_instant_row(rows: list[dict], as_of: date) -> dict | None:
    _annual, _ytd, instant = _periods(rows)
    available = [row for row in instant if row["filed"] < as_of and row["end"] <= as_of]
    return max(available, key=lambda row: (row["end"], row["filed"])) if available else None


def _company_series(payload: dict) -> dict[str, list[dict]]:
    facts = (payload.get("facts") or {}).get("us-gaap") or {}
    return {key: _best_observations(facts, aliases) for key, aliases in TAG_ALIASES.items()}


def _first_public_filing(series: dict[str, list[dict]]) -> date | None:
    filed_dates = [
        row["filed"]
        for observations in series.values()
        for row in observations
        if row["form"].startswith(("10-K", "10-Q", "20-F", "40-F"))
    ]
    return min(filed_dates) if filed_dates else None


def _company_metrics(series: dict[str, list[dict]], as_of: date) -> dict[str, float | None]:
    revenue_ttm, revenue_end, _ = _ttm(series["revenue"], as_of)
    operating_ttm, operating_end, _ = _ttm(series["operating_income"], as_of)
    income_ttm, income_end, _ = _ttm(series["net_income"], as_of)
    prior_income_ttm, prior_income_end, _ = _ttm(
        series["net_income"], as_of - timedelta(days=365)
    )
    cash_ttm, cash_end, _ = _ttm(series["operating_cash_flow"], as_of)
    capex_ttm, capex_end, _ = _ttm(series["capex"], as_of)
    gross_profit_ttm, gross_profit_end, _ = _ttm(series["gross_profit"], as_of)
    assets_row = _latest_instant_row(series["assets"], as_of)
    assets = assets_row["value"] if assets_row else None
    prior_assets_row = _latest_instant_row(series["assets"], as_of - timedelta(days=365))
    revenue_growth = _ttm_growth(series["revenue"], as_of)
    net_income_growth = _ttm_growth(series["net_income"], as_of)
    net_income_change_asset = None
    if (income_ttm is not None and prior_income_ttm is not None
            and income_end and prior_income_end and assets_row and assets and assets > 0
            and abs((income_end - prior_income_end).days - 365) <= 45
            and abs((income_end - assets_row["end"]).days) <= 60):
        net_income_change_asset = (income_ttm - prior_income_ttm) / assets
    prior_revenue_growth = _ttm_growth(series["revenue"], as_of - timedelta(days=365))
    revenue_growth_acceleration = (
        revenue_growth - prior_revenue_growth
        if revenue_growth is not None and prior_revenue_growth is not None else None
    )

    if revenue_ttm is None or revenue_ttm <= 0:
        return {}
    op_margin = None
    if operating_ttm is not None and operating_end and abs((operating_end - revenue_end).days) <= 60:
        op_margin = operating_ttm / revenue_ttm
    fcf_margin = None
    if (cash_ttm is not None and capex_ttm is not None and cash_end and capex_end
            and abs((cash_end - revenue_end).days) <= 60
            and abs((capex_end - revenue_end).days) <= 60):
        fcf_margin = (cash_ttm - abs(capex_ttm)) / revenue_ttm
    roa = None
    if income_ttm is not None and income_end and assets and assets > 0 and abs((income_end - revenue_end).days) <= 60:
        roa = income_ttm / assets
    gross_profitability = None
    if (gross_profit_ttm is not None and gross_profit_end and assets_row and assets and assets > 0
            and abs((gross_profit_end - assets_row["end"]).days) <= 60):
        gross_profitability = gross_profit_ttm / assets
    operating_profitability_asset = None
    if (operating_ttm is not None and operating_end and assets_row and assets and assets > 0
            and abs((operating_end - assets_row["end"]).days) <= 60):
        operating_profitability_asset = operating_ttm / assets
    free_cash_flow_asset = None
    if (cash_ttm is not None and capex_ttm is not None and cash_end and capex_end
            and assets_row and assets and assets > 0
            and abs((cash_end - assets_row["end"]).days) <= 60
            and abs((capex_end - assets_row["end"]).days) <= 60):
        free_cash_flow_asset = (cash_ttm - abs(capex_ttm)) / assets
    operating_cash_flow_asset = None
    if (cash_ttm is not None and cash_end and assets_row and assets and assets > 0
            and abs((cash_end - assets_row["end"]).days) <= 60):
        operating_cash_flow_asset = cash_ttm / assets
    asset_growth = None
    if (assets_row and prior_assets_row and assets_row["value"] > 0 and prior_assets_row["value"] > 0
            and abs((assets_row["end"] - prior_assets_row["end"]).days - 365) <= 90):
        asset_growth = assets_row["value"] / prior_assets_row["value"] - 1.0
    values = (revenue_growth, op_margin, fcf_margin, roa)
    if revenue_growth is None or sum(value is not None for value in values) < 2:
        return {}
    return {
        "revenue_growth": revenue_growth,
        "net_income_growth": net_income_growth,
        "net_income_change_asset": net_income_change_asset,
        "revenue_growth_acceleration": revenue_growth_acceleration,
        "operating_margin": op_margin,
        "fcf_margin": fcf_margin,
        "roa": roa,
        "gross_profitability": gross_profitability,
        "operating_profitability_asset": operating_profitability_asset,
        "operating_cash_flow_asset": operating_cash_flow_asset,
        "free_cash_flow_asset": free_cash_flow_asset,
        "asset_growth": asset_growth,
        "fundamental_end": float(revenue_end.toordinal()),
    }


def _percentile(values: dict[str, float]) -> dict[str, float]:
    if not values:
        return {}
    ordered = sorted(values.items(), key=lambda item: (item[1], item[0]))
    count = len(ordered)
    result = {}
    start = 0
    while start < count:
        end = start + 1
        while end < count and ordered[end][1] == ordered[start][1]:
            end += 1
        rank = 0.5 if count == 1 else ((start + end - 1) / 2) / (count - 1)
        for ticker, _value in ordered[start:end]:
            result[ticker] = rank
        start = end
    return result


def _market_prices(market: dict, calendar: list[date],
                   first_report_dates: dict[str, date]) -> tuple[dict, dict, dict, dict, dict, dict]:
    positions = {day: index for index, day in enumerate(calendar)}
    opens, closes, returns, dollar_volumes = {}, {}, {}, {}
    price_breaks = {}
    price_break_events = []
    trimmed_symbols = set()
    large_up_symbols = set()
    large_down_symbols = set()
    price_audit = {
        "symbols_with_report_boundary": len(first_report_dates),
        "symbols_with_pre_report_prices": 0,
        "pre_report_price_rows_excluded": 0,
        "observed_intervals_over_11x": 0,
        "observed_intervals_below_1_over_11": 0,
        "symbols_with_intervals_over_11x": 0,
        "symbols_with_intervals_below_1_over_11": 0,
        "quote_gap_intervals": 0,
        "missing_quote_sessions_between_observations": 0,
    }
    for ticker, rows in market.items():
        open_values = np.full(len(calendar), np.nan, dtype=float)
        values = np.full(len(calendar), np.nan, dtype=float)
        volumes = np.full(len(calendar), np.nan, dtype=float)
        first_report = first_report_dates.get(ticker)
        for row in rows:
            index = positions.get(row["date"])
            if index is not None:
                if first_report and row["date"] < first_report:
                    price_audit["pre_report_price_rows_excluded"] += 1
                    trimmed_symbols.add(ticker)
                    continue
                open_values[index] = float(row["open"])
                values[index] = float(row["close"])
                volumes[index] = float(row.get("volume") or 0.0)
        daily = {}
        last_index = None
        for index, value in enumerate(values):
            if not np.isfinite(value) or value <= 0:
                continue
            if last_index is not None:
                gap = index - last_index - 1
                if gap:
                    price_audit["quote_gap_intervals"] += 1
                    price_audit["missing_quote_sessions_between_observations"] += gap
                ratio = value / values[last_index]
                if (gap > MAX_UNVERIFIED_QUOTE_GAP_SESSIONS
                        or ratio > EXTREME_PRICE_RATIO
                        or ratio < 1.0 / EXTREME_PRICE_RATIO):
                    price_breaks.setdefault(ticker, set()).add(index)
                    price_break_events.append({
                        "symbol": ticker,
                        "previous_date": calendar[last_index].isoformat(),
                        "date": calendar[index].isoformat(),
                        "missing_sessions": gap,
                        "close_ratio": ratio,
                    })
                daily[index] = float(ratio - 1.0)
                if ratio > EXTREME_PRICE_RATIO:
                    price_audit["observed_intervals_over_11x"] += 1
                    large_up_symbols.add(ticker)
                if ratio < 1.0 / EXTREME_PRICE_RATIO:
                    price_audit["observed_intervals_below_1_over_11"] += 1
                    large_down_symbols.add(ticker)
            last_index = index
        opens[ticker] = open_values
        closes[ticker] = values
        returns[ticker] = daily
        dollar_volumes[ticker] = values * volumes
    price_audit["symbols_with_pre_report_prices"] = len(trimmed_symbols)
    price_audit["symbols_with_intervals_over_11x"] = len(large_up_symbols)
    price_audit["symbols_with_intervals_below_1_over_11"] = len(large_down_symbols)
    price_audit["unverified_price_break_count"] = len(price_break_events)
    price_audit["unverified_price_break_symbols"] = len(price_breaks)
    price_audit["unverified_price_breaks"] = price_break_events
    return opens, closes, returns, dollar_volumes, price_audit, price_breaks


def _monthly_positions(calendar: list[date]) -> list[int]:
    positions = []
    last_month = None
    for index, day in enumerate(calendar):
        month = (day.year, day.month)
        if index >= 253 and month != last_month:
            positions.append(index)
        last_month = month
    return positions


def _features_at_date(raw: dict[str, dict], closes: dict, dollar_volumes: dict,
                      index: int, price_breaks: dict | None = None) -> dict[str, dict]:
    candidates = {}
    signal_index = index - 1
    if signal_index < 252:
        return candidates
    for ticker, values in raw.items():
        prices = closes.get(ticker)
        if prices is None or not np.isfinite(prices[signal_index - 252:signal_index + 1]).all():
            continue
        if any(signal_index - 252 < broken_index <= signal_index
               for broken_index in (price_breaks or {}).get(ticker, ())):
            continue
        if prices[signal_index - 252] <= 0 or prices[signal_index - 21] <= 0:
            continue
        if prices[signal_index] < MIN_SHARE_PRICE:
            continue
        dollar_volume = dollar_volumes.get(ticker)
        if (dollar_volume is None
                or not np.isfinite(dollar_volume[signal_index - 19:signal_index + 1]).all()
                or float(np.mean(dollar_volume[signal_index - 19:signal_index + 1]))
                < MIN_AVERAGE_DOLLAR_VOLUME):
            continue
        momentum = float(prices[signal_index - 21] / prices[signal_index - 252] - 1.0)
        fundamentals = [values.get(name) for name in FUNDAMENTAL_FEATURES]
        if values.get("revenue_growth") is None or sum(value is not None for value in fundamentals) < 2:
            continue
        candidates[ticker] = {**values, "momentum_12_1": momentum}
    ranked = {}
    for name in FEATURES:
        valid = {ticker: float(values[name]) for ticker, values in candidates.items() if values.get(name) is not None}
        ranked[name] = _percentile(valid)
    gross_profitability_rank = _percentile({
        ticker: float(values["gross_profitability"])
        for ticker, values in candidates.items()
        if values.get("gross_profitability") is not None
    })
    operating_profitability_asset_rank = _percentile({
        ticker: float(values["operating_profitability_asset"])
        for ticker, values in candidates.items()
        if values.get("operating_profitability_asset") is not None
    })
    operating_cash_flow_asset_rank = _percentile({
        ticker: float(values["operating_cash_flow_asset"])
        for ticker, values in candidates.items()
        if values.get("operating_cash_flow_asset") is not None
    })
    free_cash_flow_asset_rank = _percentile({
        ticker: float(values["free_cash_flow_asset"])
        for ticker, values in candidates.items()
        if values.get("free_cash_flow_asset") is not None
    })
    low_asset_growth_rank = _percentile({
        ticker: -float(values["asset_growth"])
        for ticker, values in candidates.items()
        if values.get("asset_growth") is not None
    })
    net_income_growth_rank = _percentile({
        ticker: float(values["net_income_growth"])
        for ticker, values in candidates.items()
        if values.get("net_income_growth") is not None
    })
    net_income_change_asset_rank = _percentile({
        ticker: float(values["net_income_change_asset"])
        for ticker, values in candidates.items()
        if values.get("net_income_change_asset") is not None
    })
    investment_momentum_pairs = [
        (ticker, low_asset_growth_rank[ticker], ranked["momentum_12_1"][ticker])
        for ticker in low_asset_growth_rank
        if ticker in ranked["momentum_12_1"]
    ]
    independent_investment_rank = {}
    if len(investment_momentum_pairs) >= 2:
        investment_values = np.asarray([row[1] for row in investment_momentum_pairs])
        momentum_values = np.asarray([row[2] for row in investment_momentum_pairs])
        momentum_variance = float(np.var(momentum_values))
        if momentum_variance > 0:
            slope = float(np.mean(
                (momentum_values - np.mean(momentum_values))
                * (investment_values - np.mean(investment_values))
            ) / momentum_variance)
            residuals = {
                ticker: float(investment - np.mean(investment_values)
                              - slope * (momentum - np.mean(momentum_values)))
                for ticker, investment, momentum in investment_momentum_pairs
            }
            independent_investment_rank = _percentile(residuals)
    dynamic_component_ranks = {
        "revenue_growth": ranked["revenue_growth"],
        "operating_margin": ranked["operating_margin"],
        "fcf_margin": ranked["fcf_margin"],
        "roa": ranked["roa"],
        "revenue_growth_acceleration": ranked["revenue_growth_acceleration"],
        "gross_profitability": gross_profitability_rank,
        "operating_profitability_asset": operating_profitability_asset_rank,
        "operating_cash_flow_asset": operating_cash_flow_asset_rank,
        "free_cash_flow_asset": free_cash_flow_asset_rank,
        "low_asset_growth": low_asset_growth_rank,
        "net_income_growth": net_income_growth_rank,
        "net_income_change_asset": net_income_change_asset_rank,
        "momentum_12_1": ranked["momentum_12_1"],
    }
    result = {}
    for ticker, values in candidates.items():
        vector = [ranked[name].get(ticker, 0.5) for name in FEATURES]
        fundamental_values = [ranked[name][ticker] for name in BASE_FUNDAMENTAL_FEATURES
                              if ticker in ranked[name]]
        fundamental_score = float(np.mean(fundamental_values))
        momentum_score = ranked["momentum_12_1"].get(ticker, 0.5)
        acceleration_values = fundamental_values.copy()
        if ticker in ranked["revenue_growth_acceleration"]:
            acceleration_values.append(ranked["revenue_growth_acceleration"][ticker])
        acceleration_fundamental_score = float(np.mean(acceleration_values))
        quality_investment_values = [
            rank[ticker]
            for rank in (
                gross_profitability_rank,
                operating_profitability_asset_rank,
                free_cash_flow_asset_rank,
                low_asset_growth_rank,
            )
            if ticker in rank
        ]
        earnings_growth_values = [
            ranked[name][ticker]
            for name in ("revenue_growth", "operating_margin", "fcf_margin")
            if ticker in ranked[name]
        ]
        if ticker in net_income_growth_rank:
            earnings_growth_values.append(net_income_growth_rank[ticker])
        income_change_values = [
            ranked[name][ticker]
            for name in ("revenue_growth", "operating_margin", "fcf_margin")
            if ticker in ranked[name]
        ]
        if ticker in net_income_change_asset_rank:
            income_change_values.append(net_income_change_asset_rank[ticker])
        grouped_factor_values = {}
        for group, factor_names in DYNAMIC_FACTOR_GROUPS.items():
            available = [dynamic_component_ranks[factor][ticker]
                         for factor in factor_names
                         if ticker in dynamic_component_ranks[factor]]
            minimum_components = 2 if group == "quality" else 1
            grouped_factor_values[group] = (
                float(np.mean(available)) if len(available) >= minimum_components else None
            )
        result[ticker] = {
            "x": np.asarray(vector, dtype=np.float64),
            "fundamental": fundamental_score,
            "fundamental_feature_count": len(fundamental_values),
            "momentum": momentum_score,
            "fixed_hybrid": 0.5 * fundamental_score + 0.5 * momentum_score,
            "acceleration_hybrid": 0.5 * acceleration_fundamental_score + 0.5 * momentum_score,
            "growth_replacement_hybrid": 0.5 * float(np.mean([
                ranked[name][ticker]
                for name in ("revenue_growth", "operating_margin", "fcf_margin", "revenue_growth_acceleration")
                if ticker in ranked[name]
            ])) + 0.5 * momentum_score,
            "net_income_growth_hybrid": (
                0.5 * float(np.mean(earnings_growth_values)) + 0.5 * momentum_score
                if ticker in net_income_growth_rank and len(earnings_growth_values) >= 3 else None
            ),
            "net_income_change_asset_hybrid": (
                0.5 * float(np.mean(income_change_values)) + 0.5 * momentum_score
                if ticker in net_income_change_asset_rank and len(income_change_values) >= 3 else None
            ),
            "gross_profitability_hybrid": (
                0.5 * gross_profitability_rank[ticker] + 0.5 * momentum_score
                if ticker in gross_profitability_rank else None
            ),
            "operating_asset_hybrid": (
                0.5 * operating_profitability_asset_rank[ticker] + 0.5 * momentum_score
                if ticker in operating_profitability_asset_rank else None
            ),
            "ocf_asset_hybrid": (
                0.5 * operating_cash_flow_asset_rank[ticker] + 0.5 * momentum_score
                if ticker in operating_cash_flow_asset_rank else None
            ),
            "fcf_asset_hybrid": (
                0.5 * free_cash_flow_asset_rank[ticker] + 0.5 * momentum_score
                if ticker in free_cash_flow_asset_rank else None
            ),
            "low_asset_growth_hybrid": (
                0.5 * low_asset_growth_rank[ticker] + 0.5 * momentum_score
                if ticker in low_asset_growth_rank else None
            ),
            "independent_investment_hybrid": (
                0.5 * independent_investment_rank[ticker] + 0.5 * momentum_score
                if ticker in independent_investment_rank else None
            ),
            "profitability_investment_hybrid": (
                0.5 * float(np.mean(quality_investment_values)) + 0.5 * momentum_score
                if len(quality_investment_values) >= 3 else None
            ),
            "dynamic_factor_groups": grouped_factor_values,
        }
    return result


def _label_date(feature_panel: dict[str, dict], opens: dict, closes: dict,
                index: int, price_breaks: dict | None = None) -> dict[str, float]:
    outcomes = {}
    end = index + 21
    for ticker in feature_panel:
        if any(index <= broken_index <= end
               for broken_index in (price_breaks or {}).get(ticker, ())):
            continue
        start_price = opens[ticker][index]
        end_price = closes[ticker][end] if end < len(closes[ticker]) else np.nan
        if (end >= len(closes[ticker]) or not np.isfinite(start_price) or start_price <= 0
                or not np.isfinite(end_price) or end_price <= 0):
            continue
        outcomes[ticker] = float(end_price / start_price - 1.0)
    if not outcomes:
        return {}
    return _percentile(outcomes)


def _dynamic_factor_weights(panels: dict[int, dict], labels: dict[int, dict],
                            as_of_index: int) -> tuple[float, float, int]:
    history = []
    for prior_index, panel in panels.items():
        if prior_index + 21 >= as_of_index:
            continue
        target = labels.get(prior_index) or {}
        common = [ticker for ticker in panel if ticker in target]
        if len(common) < 20:
            continue
        fundamental = np.asarray([panel[ticker]["fundamental"] for ticker in common])
        momentum = np.asarray([panel[ticker]["momentum"] for ticker in common])
        forward_rank = np.asarray([target[ticker] for ticker in common])
        if np.std(fundamental) == 0 or np.std(momentum) == 0 or np.std(forward_rank) == 0:
            continue
        fundamental_ic = float(np.corrcoef(fundamental, forward_rank)[0, 1])
        momentum_ic = float(np.corrcoef(momentum, forward_rank)[0, 1])
        if math.isfinite(fundamental_ic) and math.isfinite(momentum_ic):
            history.append((prior_index, fundamental_ic, momentum_ic))
    history = sorted(history)[-DYNAMIC_IC_WINDOW:]
    if len(history) < DYNAMIC_IC_MIN_MONTHS:
        return 0.5, 0.5, len(history)
    means = [float(np.mean([row[index] for row in history])) for index in (1, 2)]
    positive = [max(0.0, value) for value in means]
    total = sum(positive)
    if total <= 0:
        return 0.5, 0.5, len(history)
    normalized = [value / total for value in positive]
    return 0.25 + 0.5 * normalized[0], 0.25 + 0.5 * normalized[1], len(history)


def _dynamic_factor_group_weights(panels: dict[int, dict], labels: dict[int, dict],
                                  as_of_index: int) -> tuple[dict[str, float], dict[str, float], dict[str, int]]:
    history = {group: [] for group in DYNAMIC_FACTOR_GROUPS}
    for prior_index, panel in panels.items():
        if prior_index + 21 >= as_of_index:
            continue
        target = labels.get(prior_index) or {}
        for group in DYNAMIC_FACTOR_GROUPS:
            common = [ticker for ticker, row in panel.items()
                      if ticker in target
                      and row.get("dynamic_factor_groups", {}).get(group) is not None]
            if len(common) < 20:
                continue
            factor_values = np.asarray([
                panel[ticker]["dynamic_factor_groups"][group] for ticker in common
            ], dtype=np.float64)
            forward_rank = np.asarray([target[ticker] for ticker in common], dtype=np.float64)
            if np.std(factor_values) == 0 or np.std(forward_rank) == 0:
                continue
            factor_ic = float(np.corrcoef(factor_values, forward_rank)[0, 1])
            if math.isfinite(factor_ic):
                history[group].append((prior_index, factor_ic))

    means = {}
    month_counts = {}
    positive = {}
    for group, values in history.items():
        recent = sorted(values)[-DYNAMIC_IC_WINDOW:]
        month_counts[group] = len(recent)
        means[group] = float(np.mean([row[1] for row in recent])) if recent else 0.0
        positive[group] = max(0.0, means[group]) if len(recent) >= DYNAMIC_IC_MIN_MONTHS else 0.0
    total = sum(positive.values())
    equal = 1.0 / len(DYNAMIC_FACTOR_GROUPS)
    weights = {
        group: 0.5 * equal + 0.5 * (positive[group] / total if total > 0 else equal)
        for group in DYNAMIC_FACTOR_GROUPS
    }
    return weights, means, month_counts


def _select_weights(panel: dict[str, dict], scores: dict[str, float]) -> dict[str, float]:
    eligible = [(ticker, score) for ticker, score in scores.items() if ticker in panel and math.isfinite(score)]
    eligible.sort(key=lambda item: (-item[1], item[0]))
    return {ticker: MAX_WEIGHT for ticker, _score in eligible[:MAX_POSITIONS]}


def _select_buffer_weights(panel: dict[str, dict], scores: dict[str, float],
                           current_holdings: dict[str, float]) -> dict[str, float]:
    eligible = [(ticker, score) for ticker, score in scores.items() if ticker in panel and math.isfinite(score)]
    eligible.sort(key=lambda item: (-item[1], item[0]))
    ranks = {ticker: rank for rank, (ticker, _score) in enumerate(eligible, start=1)}
    retained = sorted(
        (ticker for ticker in current_holdings if ranks.get(ticker, MAX_POSITIONS * 2 + 1) <= MAX_POSITIONS * 2),
        key=lambda ticker: ranks[ticker],
    )[:MAX_POSITIONS]
    selected = list(retained)
    selected_set = set(selected)
    for ticker, _score in eligible:
        if ticker not in selected_set:
            selected.append(ticker)
            selected_set.add(ticker)
            if len(selected) == MAX_POSITIONS:
                break
    weights = {
        ticker: min(max(0.0, float(current_holdings.get(ticker, 0.0))), DAILY_WEIGHT_CAP)
        for ticker in retained
    }
    for ticker in selected:
        if ticker not in weights:
            weights[ticker] = MAX_WEIGHT
    return weights


def _simulate(market: dict, calendar: list[date], opens: dict, closes: dict, daily_returns: dict,
              rebalances: list[int], panels: dict, labels: dict,
              price_breaks: dict | None = None) -> dict[str, list[dict]]:
    strategies = (
        "ridge_dynamic", "hgb_factor_rank", "fundamental_momentum", "fundamental_momentum_buffer",
        "fundamental_acceleration",
        "fundamental_momentum_market_guard",
        "factor_ic_dynamic", "factor_ic_groups_dynamic", "quality_gate_momentum", "growth_replacement_momentum",
        "gross_profitability_momentum", "net_income_growth_momentum",
        "net_income_change_asset_momentum",
        "operating_asset_momentum", "ocf_asset_momentum", "fcf_asset_momentum",
        "low_asset_growth_momentum", "profitability_investment_momentum",
        "independent_investment_momentum",
        "momentum_median_gate", "fundamental_only", "momentum_only",
    )
    daily = {name: [] for name in strategies}
    holdings = {name: {} for name in strategies}
    holding_sessions = {name: defaultdict(int) for name in strategies}
    rebalance_count = {name: defaultdict(int) for name in strategies}
    weighted_return_sum = {name: defaultdict(float) for name in strategies}
    max_daily_close_weight = {name: 0.0 for name in strategies}
    max_pre_trade_open_weight = {name: 0.0 for name in strategies}
    max_post_trade_open_weight = {name: 0.0 for name in strategies}
    missing_open_audit = {
        name: {"sessions": 0, "position_days": 0, "weight_sessions": 0.0, "peak_weight": 0.0}
        for name in strategies
    }
    held_price_break_audit = {name: [] for name in strategies}
    last_ridge_fit = None
    ridge_model = None
    last_hgb_fit = None
    hgb_model = None
    dynamic_weight_history = []
    dynamic_group_weight_history = []
    buffer_allocation_history = []
    market_guard_history = []
    quality_gate_coverage = []
    gross_profitability_coverage = []
    factor_candidate_coverage = {
        name: [] for name in (
            "operating_asset_momentum", "ocf_asset_momentum", "fcf_asset_momentum",
            "low_asset_growth_momentum", "profitability_investment_momentum",
            "independent_investment_momentum", "net_income_growth_momentum",
            "net_income_change_asset_momentum",
        )
    }
    rebalances_set = set(rebalances)
    start_index = rebalances[0]
    last_close = {}
    for ticker, values in closes.items():
        prior = np.flatnonzero(np.isfinite(values[:start_index]) & (values[:start_index] > 0))
        if len(prior):
            last_close[ticker] = float(values[prior[-1]])

    for index in range(start_index, len(calendar)):
        day = calendar[index]
        current_open_available = {
            ticker for ticker in market
            if np.isfinite(opens[ticker][index]) and opens[ticker][index] > 0
        }
        for name in strategies:
            for ticker, weight in holdings[name].items():
                if index in (price_breaks or {}).get(ticker, ()):
                    held_price_break_audit[name].append({
                        "symbol": ticker,
                        "date": day.isoformat(),
                        "held_weight_before_open": weight,
                        "event": "持仓跨越未核实价格断点；该策略收益路径不能视为已验证",
                    })
            missing = 0
            overnight_returns = {}
            pre_open_values = {}
            for ticker, weight in holdings[name].items():
                open_price = opens[ticker][index]
                close_price = closes[ticker][index]
                previous_close = last_close.get(ticker)
                if np.isfinite(open_price) and open_price > 0 and previous_close and previous_close > 0:
                    overnight_returns[ticker] = float(open_price / previous_close - 1.0)
                elif np.isfinite(close_price) and close_price > 0 and previous_close and previous_close > 0:
                    overnight_returns[ticker] = float(close_price / previous_close - 1.0)
                else:
                    overnight_returns[ticker] = 0.0
                    missing += 1
                holding_sessions[name][ticker] += 1
                daily_return = daily_returns.get(ticker, {}).get(index)
                if daily_return is not None:
                    weighted_return_sum[name][ticker] += weight * daily_return
                pre_open_values[ticker] = weight * (1.0 + overnight_returns[ticker])

            cash_weight = max(0.0, 1.0 - sum(holdings[name].values()))
            overnight_growth = cash_weight + sum(pre_open_values.values())
            if overnight_growth <= 0:
                overnight_growth = 1.0
                pre_open_weights = {}
            else:
                pre_open_weights = {
                    ticker: value / overnight_growth
                    for ticker, value in pre_open_values.items() if value > 0
                }
            max_pre_trade_open_weight[name] = max(
                max_pre_trade_open_weight[name], max(pre_open_weights.values(), default=0.0)
            )
            pre_execution_open_weights = (
                dict(pre_open_weights) if name in SCHWAB_FEE_STRATEGIES else {}
            )

            open_cap_turnover = 0.0
            for ticker, weight in list(pre_open_weights.items()):
                if weight > DAILY_WEIGHT_CAP and ticker in current_open_available:
                    open_cap_turnover += weight - DAILY_WEIGHT_CAP
                    pre_open_weights[ticker] = DAILY_WEIGHT_CAP

            turnover = 0.0
            desired_weights = {
                ticker: min(weight, DAILY_WEIGHT_CAP)
                for ticker, weight in pre_open_weights.items()
                if ticker in current_open_available
            }
            frozen_weights = {
                ticker: weight for ticker, weight in pre_open_weights.items()
                if ticker not in current_open_available
            }
            if frozen_weights:
                frozen_weight = sum(frozen_weights.values())
                audit = missing_open_audit[name]
                audit["sessions"] += 1
                audit["position_days"] += len(frozen_weights)
                audit["weight_sessions"] += frozen_weight
                audit["peak_weight"] = max(audit["peak_weight"], frozen_weight)
            # 没有开盘价时无法成交，继续持有估值权重，不应假设已卖出。
            desired_weights.update(frozen_weights)
            if index in rebalances_set:
                panel = panels.get(index, {})
                if name == "ridge_dynamic":
                    train_x, train_y, train_months = [], [], set()
                    for prior_index, prior_panel in panels.items():
                        if prior_index >= index:
                            continue
                        target = labels.get(prior_index) or {}
                        if prior_index + 21 >= index:
                            continue
                        for ticker, percentile in target.items():
                            row = prior_panel.get(ticker)
                            if row is not None:
                                train_x.append(row["x"])
                                train_y.append(percentile)
                                train_months.add(prior_index)
                    if len(train_months) >= TRAINING_MIN_MONTHS and len(train_y) >= 1000:
                        ridge_model = Ridge(alpha=RIDGE_ALPHA)
                        ridge_model.fit(np.asarray(train_x), np.asarray(train_y))
                        last_ridge_fit = day
                if name == "hgb_factor_rank":
                    train_x, train_y, train_months = [], [], set()
                    training_indices = [
                        prior_index for prior_index in sorted(panels)
                        if prior_index < index and prior_index + 21 < index
                    ][-36:]
                    for prior_index in training_indices:
                        prior_panel = panels[prior_index]
                        target = labels.get(prior_index) or {}
                        for ticker, percentile in target.items():
                            row = prior_panel.get(ticker)
                            if row is not None:
                                train_x.append(row["x"])
                                train_y.append(percentile)
                                train_months.add(prior_index)
                    if len(train_months) >= TRAINING_MIN_MONTHS and len(train_y) >= 1000:
                        hgb_model = HistGradientBoostingRegressor(
                            loss="squared_error",
                            learning_rate=0.05,
                            max_iter=80,
                            max_leaf_nodes=7,
                            min_samples_leaf=200,
                            l2_regularization=10.0,
                            random_state=0,
                        )
                        hgb_model.fit(np.asarray(train_x), np.asarray(train_y))
                        last_hgb_fit = day
                if name == "ridge_dynamic" and ridge_model is not None:
                    tickers = list(panel)
                    matrix = np.asarray([panel[ticker]["x"] for ticker in tickers])
                    predicted = ridge_model.predict(matrix)
                    scores = dict(zip(tickers, predicted.tolist()))
                elif name == "hgb_factor_rank" and hgb_model is not None:
                    tickers = list(panel)
                    matrix = np.asarray([panel[ticker]["x"] for ticker in tickers])
                    predicted = hgb_model.predict(matrix)
                    scores = dict(zip(tickers, predicted.tolist()))
                elif name == "factor_ic_dynamic":
                    fundamental_weight, momentum_weight, history_months = _dynamic_factor_weights(
                        panels, labels, index
                    )
                    dynamic_weight_history.append({
                        "date": day.isoformat(),
                        "fundamental_weight": fundamental_weight,
                        "momentum_weight": momentum_weight,
                        "history_months": history_months,
                    })
                    scores = {
                        ticker: fundamental_weight * row["fundamental"]
                        + momentum_weight * row["momentum"]
                        for ticker, row in panel.items()
                    }
                elif name == "factor_ic_groups_dynamic":
                    group_weights, group_ics, group_months = _dynamic_factor_group_weights(
                        panels, labels, index
                    )
                    dynamic_group_weight_history.append({
                        "date": day.isoformat(),
                        "weights": group_weights,
                        "mean_rank_ic": group_ics,
                        "history_months": group_months,
                    })
                    scores = {}
                    for ticker, row in panel.items():
                        components = row.get("dynamic_factor_groups", {})
                        if components.get("quality") is None or components.get("momentum") is None:
                            continue
                        available = {
                            group: value for group, value in components.items()
                            if value is not None and group_weights[group] > 0
                        }
                        total_weight = sum(group_weights[group] for group in available)
                        if total_weight > 0:
                            scores[ticker] = sum(
                                group_weights[group] * value
                                for group, value in available.items()
                            ) / total_weight
                elif name == "fundamental_acceleration":
                    scores = {ticker: row["acceleration_hybrid"] for ticker, row in panel.items()}
                elif name == "quality_gate_momentum":
                    scores = {
                        ticker: row["momentum"] for ticker, row in panel.items()
                        if row["fundamental_feature_count"] == len(BASE_FUNDAMENTAL_FEATURES)
                        and row["fundamental"] >= 0.5 and row["momentum"] >= 0.5
                    }
                    quality_gate_coverage.append({
                        "date": day.isoformat(),
                        "eligible_symbols": len(scores),
                        "selected_symbols": min(len(scores), MAX_POSITIONS),
                        "invested_weight": min(len(scores), MAX_POSITIONS) * MAX_WEIGHT,
                    })
                elif name == "growth_replacement_momentum":
                    scores = {
                        ticker: row["growth_replacement_hybrid"]
                        for ticker, row in panel.items()
                    }
                elif name == "gross_profitability_momentum":
                    scores = {
                        ticker: row["gross_profitability_hybrid"]
                        for ticker, row in panel.items()
                        if row["gross_profitability_hybrid"] is not None
                    }
                    gross_profitability_coverage.append({
                        "date": day.isoformat(),
                        "eligible_symbols": len(scores),
                        "selected_symbols": min(len(scores), MAX_POSITIONS),
                        "invested_weight": min(len(scores), MAX_POSITIONS) * MAX_WEIGHT,
                    })
                elif name in factor_candidate_coverage:
                    score_field = {
                        "operating_asset_momentum": "operating_asset_hybrid",
                        "ocf_asset_momentum": "ocf_asset_hybrid",
                        "fcf_asset_momentum": "fcf_asset_hybrid",
                        "low_asset_growth_momentum": "low_asset_growth_hybrid",
                        "profitability_investment_momentum": "profitability_investment_hybrid",
                        "independent_investment_momentum": "independent_investment_hybrid",
                        "net_income_growth_momentum": "net_income_growth_hybrid",
                        "net_income_change_asset_momentum": "net_income_change_asset_hybrid",
                    }[name]
                    scores = {
                        ticker: row[score_field]
                        for ticker, row in panel.items()
                        if row[score_field] is not None
                    }
                    factor_candidate_coverage[name].append({
                        "date": day.isoformat(),
                        "eligible_symbols": len(scores),
                        "selected_symbols": min(len(scores), MAX_POSITIONS),
                        "invested_weight": min(len(scores), MAX_POSITIONS) * MAX_WEIGHT,
                    })
                elif name == "momentum_median_gate":
                    scores = {
                        ticker: row["fixed_hybrid"] for ticker, row in panel.items()
                        if row["momentum"] >= 0.5
                    }
                elif name in {"ridge_dynamic", "fundamental_momentum", "fundamental_momentum_buffer",
                              "fundamental_momentum_market_guard", "hgb_factor_rank"}:
                    scores = {ticker: row["fixed_hybrid"] for ticker, row in panel.items()}
                elif name == "fundamental_only":
                    scores = {ticker: row["fundamental"] for ticker, row in panel.items()}
                else:
                    scores = {ticker: row["momentum"] for ticker, row in panel.items()}
                current_weights = dict(desired_weights)
                target_weights = (
                    _select_buffer_weights(panel, scores, current_weights)
                    if name == "fundamental_momentum_buffer"
                    else _select_weights(panel, scores)
                )
                target_weights = {
                    ticker: weight for ticker, weight in target_weights.items()
                    if ticker in current_open_available and ticker not in frozen_weights
                }
                target_budget = max(0.0, 1.0 - sum(frozen_weights.values()))
                if name == "fundamental_momentum_buffer":
                    retained_weights = {
                        ticker: weight for ticker, weight in target_weights.items()
                        if ticker in current_weights
                    }
                    new_weights = {
                        ticker: weight for ticker, weight in target_weights.items()
                        if ticker not in current_weights
                    }
                    retained_total = sum(retained_weights.values())
                    if retained_total > target_budget and retained_total > 0:
                        retained_scale = target_budget / retained_total
                        retained_weights = {
                            ticker: weight * retained_scale
                            for ticker, weight in retained_weights.items()
                        }
                    remaining_budget = max(0.0, target_budget - sum(retained_weights.values()))
                    new_total = sum(new_weights.values())
                    new_scale = min(1.0, remaining_budget / new_total) if new_total else 0.0
                    desired_weights = {
                        **frozen_weights,
                        **retained_weights,
                        **{ticker: weight * new_scale for ticker, weight in new_weights.items()},
                    }
                else:
                    target_total = sum(target_weights.values())
                    target_scale = min(1.0, target_budget / target_total) if target_total else 0.0
                    desired_weights = {
                        **frozen_weights,
                        **{ticker: weight * target_scale for ticker, weight in target_weights.items()},
                    }
                if name == "fundamental_momentum_market_guard":
                    signal_index = index - 1
                    spy = closes["SPY"]
                    spy_momentum = float(spy[signal_index - 21] / spy[signal_index - 252] - 1.0)
                    exposure = 0.5 if spy_momentum < 0 else 1.0
                    desired_weights = {
                        ticker: weight * exposure if ticker in current_open_available else weight
                        for ticker, weight in desired_weights.items()
                    }
                    market_guard_history.append({
                        "date": day.isoformat(),
                        "signal": spy_momentum,
                        "exposure": exposure,
                    })
                if name == "fundamental_momentum_buffer":
                    retained_symbols = [ticker for ticker in target_weights if ticker in current_weights]
                    new_symbols = [ticker for ticker in target_weights if ticker not in current_weights]
                    invested_weight = sum(desired_weights.values())
                    buffer_allocation_history.append({
                        "date": day.isoformat(),
                        "retained_positions": len(retained_symbols),
                        "new_positions": len(new_symbols),
                        "retained_weight": sum(desired_weights.get(ticker, 0.0) for ticker in retained_symbols),
                        "new_position_weight": sum(desired_weights.get(ticker, 0.0) for ticker in new_symbols),
                        "invested_weight": invested_weight,
                        "cash_weight": max(0.0, 1.0 - invested_weight),
                        "largest_position_weight": max(desired_weights.values(), default=0.0),
                    })
                for ticker in target_weights:
                    rebalance_count[name][ticker] += 1
            open_fee_orders = []
            if name in SCHWAB_FEE_STRATEGIES:
                for ticker in set(desired_weights) | set(pre_execution_open_weights):
                    delta = desired_weights.get(ticker, 0.0) - pre_execution_open_weights.get(ticker, 0.0)
                    price = opens[ticker][index]
                    if (abs(delta) > 1e-10 and np.isfinite(price) and price > 0):
                        open_fee_orders.append({
                            "side": "buy" if delta > 0 else "sell",
                            "weight": abs(delta),
                            "price": float(price),
                        })
            turnover = open_cap_turnover + sum(
                abs(desired_weights.get(ticker, 0.0) - pre_open_weights.get(ticker, 0.0))
                for ticker in set(desired_weights) | set(pre_open_weights)
            )
            open_turnover = turnover
            max_post_trade_open_weight[name] = max(
                max_post_trade_open_weight[name], max(desired_weights.values(), default=0.0)
            )
            post_trade_cash = max(0.0, 1.0 - sum(desired_weights.values()))
            intraday_growth = post_trade_cash + sum(
                weight * (1.0 + (
                    float(closes[ticker][index] / opens[ticker][index] - 1.0)
                    if np.isfinite(opens[ticker][index]) and opens[ticker][index] > 0
                    and np.isfinite(closes[ticker][index]) and closes[ticker][index] > 0
                    else 0.0
                ))
                for ticker, weight in desired_weights.items()
            )
            if intraday_growth <= 0:
                intraday_growth = 1.0
                holdings[name] = {}
            else:
                holdings[name] = {
                    ticker: weight * (1.0 + (
                        float(closes[ticker][index] / opens[ticker][index] - 1.0)
                        if np.isfinite(opens[ticker][index]) and opens[ticker][index] > 0
                        and np.isfinite(closes[ticker][index]) and closes[ticker][index] > 0
                        else 0.0
                    )) / intraday_growth
                    for ticker, weight in desired_weights.items()
                    if weight > 0
                }
            close_cap_turnover = 0.0
            close_fee_orders = []
            for ticker, weight in list(holdings[name].items()):
                close_price = closes[ticker][index]
                if (weight > DAILY_WEIGHT_CAP and np.isfinite(close_price)
                        and close_price > 0):
                    trim_weight = weight - DAILY_WEIGHT_CAP
                    close_cap_turnover += trim_weight
                    if name in SCHWAB_FEE_STRATEGIES:
                        close_fee_orders.append({
                            "side": "sell",
                            "weight": trim_weight,
                            "price": float(close_price),
                        })
                    holdings[name][ticker] = DAILY_WEIGHT_CAP
            turnover += close_cap_turnover
            max_daily_close_weight[name] = max(
                max_daily_close_weight[name], max(holdings[name].values(), default=0.0)
            )
            gross = overnight_growth * intraday_growth - 1.0
            daily_row = {
                "date": day,
                "gross": gross,
                "overnight_growth": overnight_growth,
                "intraday_growth": intraday_growth,
                "turnover": turnover,
                "open_turnover": open_turnover,
                "close_turnover": close_cap_turnover,
                "missing": missing,
            }
            if name in SCHWAB_FEE_STRATEGIES:
                daily_row["schwab_fee_orders"] = {
                    "open": open_fee_orders,
                    "close": close_fee_orders,
                }
            daily[name].append(daily_row)
        for ticker, values in closes.items():
            close_price = values[index]
            if np.isfinite(close_price) and close_price > 0:
                last_close[ticker] = float(close_price)
    return {
        "daily": daily,
        "last_ridge_fit": last_ridge_fit,
        "last_hgb_fit": last_hgb_fit,
        "max_daily_close_weight": max_daily_close_weight,
        "max_pre_trade_open_weight": max_pre_trade_open_weight,
        "max_post_trade_open_weight": max_post_trade_open_weight,
        "missing_open_audit": missing_open_audit,
        "held_price_break_audit": held_price_break_audit,
        "dynamic_weight_history": dynamic_weight_history,
        "dynamic_group_weight_history": dynamic_group_weight_history,
        "buffer_allocation_history": buffer_allocation_history,
        "market_guard_history": market_guard_history,
        "quality_gate_coverage": quality_gate_coverage,
        "gross_profitability_coverage": gross_profitability_coverage,
        "factor_candidate_coverage": factor_candidate_coverage,
        "position_audit": {
            name: {
                ticker: {
                    "holding_sessions": holding_sessions[name][ticker],
                    "rebalance_count": rebalance_count[name][ticker],
                    "weighted_return_sum": weighted_return_sum[name][ticker],
                }
                for ticker in holding_sessions[name]
            }
            for name in strategies
        },
    }


def _missing_return_audit(daily: dict[str, list[dict]]) -> dict:
    audit = {}
    for strategy, rows in daily.items():
        periods = {"全区间": rows}
        periods.update({
            name: [row for row in rows if start <= row["date"] <= end]
            for name, (start, end) in WINDOWS.items()
        })
        audit[strategy] = {}
        for period, selected in periods.items():
            missing = [int(row.get("missing") or 0) for row in selected]
            audit[strategy][period] = {
                "sessions": len(selected),
                "sessions_with_missing_returns": sum(value > 0 for value in missing),
                "missing_position_days": sum(missing),
                "unpriced_weight_sessions": round(sum(missing) * MAX_WEIGHT, 6),
                "peak_missing_positions": max(missing, default=0),
                "peak_unpriced_weight": round(max(missing, default=0) * MAX_WEIGHT, 6),
                "handling": "缺价日收益暂按 0；恢复报价时将相对上一可观察收盘价的累计变动计入恢复日。缺价期间路径未知。",
            }
    return audit


def _selection_diagnostics(position_audit: dict[str, dict[str, dict]]) -> dict:
    diagnostics = {}
    examples = ("NVDA", "AAPL", "MSFT", "INTC", "MU", "AMD")
    for strategy, rows in position_audit.items():
        ordered = sorted(rows.items(), key=lambda item: item[1]["holding_sessions"], reverse=True)
        contributors = sorted(
            rows.items(), key=lambda item: item[1]["weighted_return_sum"], reverse=True
        )
        def summarize(item: tuple[str, dict]) -> dict:
            ticker, values = item
            return {"symbol": ticker, **values}

        diagnostics[strategy] = {
            "most_held": [summarize(item) for item in ordered[:15]],
            "largest_positive_weighted_return_sum": [summarize(item) for item in contributors[:15]],
            "largest_negative_weighted_return_sum": [summarize(item) for item in contributors[-15:]],
            "requested_large_cap_examples": {
                ticker: summarize((ticker, rows[ticker])) if ticker in rows else {
                    "symbol": ticker, "holding_sessions": 0, "rebalance_count": 0,
                    "weighted_return_sum": 0.0
                }
                for ticker in examples
            },
            "contribution_note": "weighted_return_sum 是持仓日权重乘个股简单收益的累计值，未扣成本且未计复利交互项，仅用于归因排序。",
        }
    return diagnostics


def _net_rows(rows: list[dict], bps: int) -> list[dict]:
    result = []
    for row in rows:
        open_turnover = row.get("open_turnover", row["turnover"])
        close_turnover = row.get("close_turnover", 0.0)
        open_cost_factor = 1.0 - open_turnover * bps / 10000.0
        close_cost_factor = 1.0 - close_turnover * bps / 10000.0
        if "overnight_growth" in row and "intraday_growth" in row:
            net = (row["overnight_growth"] * open_cost_factor
                   * row["intraday_growth"] * close_cost_factor - 1.0)
        else:
            net = (1.0 + row["gross"]) * open_cost_factor * close_cost_factor - 1.0
        result.append({**row, "net": net})
    return result


def _stats(rows: list[dict], start: date, end: date, bps: int) -> dict:
    selected = [row for row in rows if start <= row["date"] <= end]
    if not selected:
        return {}
    net = _net_rows(selected, bps)
    return base._stats([row["date"] for row in net], [row["net"] for row in net],
                       [row["turnover"] for row in net], bps)


def _order_fee_components(execution_date: date, equity: float, orders: list[dict]) -> dict:
    totals = {
        "order_count": 0,
        "commission_usd": 0.0,
        "sec_section31_reference_usd": 0.0,
        "finra_taf_reference_usd": 0.0,
    }
    for order in orders:
        notional = equity * float(order["weight"])
        price = float(order["price"])
        if notional <= 0 or price <= 0:
            continue
        fees = schwab_costs.estimated_online_equity_order_fees(
            execution_date,
            str(order["side"]),
            notional,
            notional / price,
        )
        totals["order_count"] += 1
        totals["commission_usd"] += fees["commission"]
        totals["sec_section31_reference_usd"] += fees["sec_section31_reference"]
        totals["finra_taf_reference_usd"] += fees["finra_taf_reference"]
    return totals


def _net_rows_with_schwab_fees(rows: list[dict], bps: int) -> list[dict]:
    equity = INITIAL_CAPITAL_USD
    result = []
    for row in rows:
        day = row["date"]
        events = row.get("schwab_fee_orders") or {}
        overnight_growth = row.get("overnight_growth", 1.0 + row["gross"])
        intraday_growth = row.get("intraday_growth", 1.0)
        open_equity = equity * overnight_growth
        open_fees = _order_fee_components(day, open_equity, events.get("open", []))
        open_slippage = open_equity * row.get("open_turnover", row["turnover"]) * bps / 10000.0
        after_open = open_equity - open_slippage - sum(
            open_fees[key] for key in (
                "commission_usd", "sec_section31_reference_usd", "finra_taf_reference_usd"
            )
        )
        close_equity = after_open * intraday_growth
        close_fees = _order_fee_components(day, close_equity, events.get("close", []))
        close_slippage = close_equity * row.get("close_turnover", 0.0) * bps / 10000.0
        ending_equity = close_equity - close_slippage - sum(
            close_fees[key] for key in (
                "commission_usd", "sec_section31_reference_usd", "finra_taf_reference_usd"
            )
        )
        if equity <= 0 or ending_equity <= 0:
            raise ValueError("订单费用估算导致回测权益非正")
        result.append({
            **row,
            "net": ending_equity / equity - 1.0,
            "schwab_order_count": open_fees["order_count"] + close_fees["order_count"],
            "schwab_commission_usd": open_fees["commission_usd"] + close_fees["commission_usd"],
            "schwab_sec_section31_reference_usd": (
                open_fees["sec_section31_reference_usd"] + close_fees["sec_section31_reference_usd"]
            ),
            "schwab_finra_taf_reference_usd": (
                open_fees["finra_taf_reference_usd"] + close_fees["finra_taf_reference_usd"]
            ),
            "slippage_usd": open_slippage + close_slippage,
        })
        equity = ending_equity
    return result


def _schwab_fee_stats(rows: list[dict], start: date, end: date, bps: int) -> dict:
    net_rows = _net_rows_with_schwab_fees(rows, bps)
    selected = [row for row in net_rows if start <= row["date"] <= end]
    if not selected:
        return {}
    stats = base._stats(
        [row["date"] for row in selected],
        [row["net"] for row in selected],
        [row["turnover"] for row in selected],
        0,
    )
    gross_multiple = math.prod(1.0 + row["gross"] for row in selected)
    net_multiple = math.prod(1.0 + row["net"] for row in selected)
    stats["estimated_cost"] = (
        1.0 - net_multiple / gross_multiple if gross_multiple > 0 else None
    )
    stats["schwab_fee_estimate"] = {
        "initial_capital_usd": INITIAL_CAPITAL_USD,
        "order_count": sum(row["schwab_order_count"] for row in selected),
        "commission_usd": sum(row["schwab_commission_usd"] for row in selected),
        "sec_section31_reference_usd": sum(
            row["schwab_sec_section31_reference_usd"] for row in selected
        ),
        "finra_taf_reference_usd": sum(
            row["schwab_finra_taf_reference_usd"] for row in selected
        ),
        "slippage_usd": sum(row["slippage_usd"] for row in selected),
    }
    return stats


def _benchmark_stats(symbol: str, calendar: list[date], opens: dict, closes: dict,
                     first_index: int, start: date, end: date, bps: int) -> dict:
    rows = []
    previous_close = (
        float(closes[symbol][first_index - 1])
        if first_index > 0 and np.isfinite(closes[symbol][first_index - 1])
        and closes[symbol][first_index - 1] > 0 else None
    )
    for index in range(first_index, len(calendar)):
        open_price = opens[symbol][index]
        close_price = closes[symbol][index]
        first_day = index == first_index
        if first_day:
            overnight_growth = 1.0
        elif previous_close and previous_close > 0 and np.isfinite(open_price) and open_price > 0:
            overnight_growth = float(open_price / previous_close)
        elif previous_close and previous_close > 0 and np.isfinite(close_price) and close_price > 0:
            overnight_growth = float(close_price / previous_close)
        else:
            overnight_growth = 1.0
        if np.isfinite(open_price) and open_price > 0 and np.isfinite(close_price) and close_price > 0:
            intraday_growth = float(close_price / open_price)
        else:
            intraday_growth = 1.0
        gross = overnight_growth * intraday_growth - 1.0
        rows.append({
            "date": calendar[index],
            "gross": gross,
            "overnight_growth": overnight_growth,
            "intraday_growth": intraday_growth,
            "turnover": 1.0 if first_day else 0.0,
        })
        if np.isfinite(close_price) and close_price > 0:
            previous_close = float(close_price)
    return _stats(rows, start, end, bps)


def _evaluate(daily: dict, market: dict, calendar: list[date], opens: dict, closes: dict) -> dict:
    results = {}
    for strategy, rows in daily.items():
        results[strategy] = {
            period: {
                f"{bps}bp": _stats(rows, *window, bps)
                for bps in REBALANCE_COSTS_BPS
            }
            for period, window in WINDOWS.items()
        }
    first_day = next(iter(daily.values()))[0]["date"]
    first_index = calendar.index(first_day)
    benchmarks = {
        symbol: {
            period: {
                f"{bps}bp": _benchmark_stats(symbol, calendar, opens, closes,
                                              first_index, *window, bps)
                for bps in REBALANCE_COSTS_BPS
            }
            for period, window in WINDOWS.items()
        }
        for symbol in ("SPY", "QQQ")
    }
    schwab_fee_estimates = {
        "initial_capital_usd": INITIAL_CAPITAL_USD,
        "method": (
            "仅对主策略与缓冲对照逐票记录开盘/收盘订单；按历史线上上市股票佣金表、"
            "SEC第31条与FINRA活动费参考值估算，并叠加每边5/10基点滑点。"
            "SEC/FINRA参考费不等于嘉信账单中的Industry Fee，且不含末日强制平仓。"
        ),
        "strategies": {
            name: {
                period: {
                    f"{bps}bp": _schwab_fee_stats(rows, *window, bps)
                    for bps in REBALANCE_COSTS_BPS
                }
                for period, window in WINDOWS.items()
            }
            for name in sorted(SCHWAB_FEE_STRATEGIES)
            if name in daily
            for rows in [daily[name]]
        },
    }
    return {
        "strategies": results,
        "benchmarks": benchmarks,
        "schwab_order_fee_estimates": schwab_fee_estimates,
    }


def run() -> Path:
    if OUTPUT.exists():
        raise RuntimeError("本版本结果已存在；为保持留出期只评估一次，已停止")
    if not ARCHIVE.exists():
        raise RuntimeError("缺少 SEC companyfacts 批量档案")

    market, _source_counts = base.load_market()
    calendar = [row["date"] for row in market["SPY"] if row["date"] >= HISTORY_START]
    eligible_symbols = _eligible_stock_symbols()
    symbols = (set(market) & eligible_symbols) - {"SPY", "QQQ"}
    market = {symbol: rows for symbol, rows in market.items()
              if symbol in symbols or symbol in {"SPY", "QQQ"}}
    ticker_map = _read_ticker_map()
    symbol_ciks = {symbol: ticker_map[symbol] for symbol in symbols if symbol in ticker_map}
    archive = zipfile.ZipFile(ARCHIVE)
    archive_names = {Path(name).stem.upper(): name for name in archive.namelist()}

    rebalance_indices = _monthly_positions(calendar)
    raw_by_day = {index: {} for index in rebalance_indices}
    fundamentals_found = set()
    first_report_dates = {}
    parsed = 0
    for ticker, cik in symbol_ciks.items():
        member = archive_names.get(f"CIK{cik:010d}")
        if member is None:
            continue
        payload = json.loads(archive.read(member))
        series = _company_series(payload)
        parsed += 1
        first_report = _first_public_filing(series)
        if first_report:
            first_report_dates[ticker] = first_report
        for index in rebalance_indices:
            metrics = _company_metrics(series, calendar[index - 1])
            if metrics:
                raw_by_day[index][ticker] = metrics
                fundamentals_found.add(ticker)
    archive.close()

    opens, closes, daily_returns, dollar_volumes, price_audit, price_breaks = _market_prices(
        market, calendar, first_report_dates
    )
    panels = {
        index: _features_at_date(raw, closes, dollar_volumes, index, price_breaks)
        for index, raw in raw_by_day.items()
    }
    labels = {
        index: _label_date(panel, opens, closes, index, price_breaks)
        for index, panel in panels.items()
    }
    simulation = _simulate(market, calendar, opens, closes, daily_returns,
                           list(panels), panels, labels, price_breaks)
    buffer_fee_rows = _net_rows_with_schwab_fees(
        simulation["daily"]["fundamental_momentum_buffer"], 5
    )
    buffer_cost_by_date = {
        row["date"].isoformat(): {
            "order_count": row["schwab_order_count"],
            "commission_usd": row["schwab_commission_usd"],
            "sec_section31_reference_usd": row["schwab_sec_section31_reference_usd"],
            "finra_taf_reference_usd": row["schwab_finra_taf_reference_usd"],
            "slippage_usd": row["slippage_usd"],
        }
        for row in buffer_fee_rows
    }
    for allocation in simulation["buffer_allocation_history"]:
        allocation["same_day_order_costs_5bp"] = buffer_cost_by_date.get(allocation["date"], {})
    evaluation = _evaluate(simulation["daily"], market, calendar, opens, closes)
    missing_return_audit = _missing_return_audit(simulation["daily"])
    selection_diagnostics = _selection_diagnostics(simulation["position_audit"])
    latest_day = calendar[-1]
    all_stats = evaluation["strategies"][PRIMARY_STRATEGY]["全区间"]["5bp"]
    holdout_stats = evaluation["strategies"][PRIMARY_STRATEGY]["留出期"]["5bp"]
    benchmark_holdout = {symbol: evaluation["benchmarks"][symbol]["留出期"]["5bp"]["cagr"]
                         for symbol in ("SPY", "QQQ")}
    quality_candidate_full = evaluation["strategies"]["quality_gate_momentum"]["全区间"]
    quality_candidate_holdout = evaluation["strategies"]["quality_gate_momentum"]["留出期"]
    hgb_candidate_full = evaluation["strategies"]["hgb_factor_rank"]["全区间"]
    hgb_candidate_holdout = evaluation["strategies"]["hgb_factor_rank"]["留出期"]
    growth_candidate_full = evaluation["strategies"]["growth_replacement_momentum"]["全区间"]
    growth_candidate_holdout = evaluation["strategies"]["growth_replacement_momentum"]["留出期"]
    gross_profitability_candidate_full = evaluation["strategies"]["gross_profitability_momentum"]["全区间"]
    gross_profitability_candidate_holdout = evaluation["strategies"]["gross_profitability_momentum"]["留出期"]
    factor_candidate_ids = (
        "operating_asset_momentum", "ocf_asset_momentum", "fcf_asset_momentum",
        "low_asset_growth_momentum", "profitability_investment_momentum",
        "independent_investment_momentum", "net_income_growth_momentum",
        "net_income_change_asset_momentum",
    )
    quality_benchmarks_full = {symbol: evaluation["benchmarks"][symbol]["全区间"]["5bp"]["cagr"]
                               for symbol in ("SPY", "QQQ")}
    quality_benchmarks_holdout = {symbol: evaluation["benchmarks"][symbol]["留出期"]["5bp"]["cagr"]
                                  for symbol in ("SPY", "QQQ")}
    development_gates = {}
    for candidate in (
        "fundamental_acceleration", "fundamental_momentum_buffer", "fundamental_momentum_market_guard",
        "factor_ic_dynamic", "factor_ic_groups_dynamic", "quality_gate_momentum",
        "growth_replacement_momentum", "gross_profitability_momentum",
        *factor_candidate_ids, "momentum_median_gate", "hgb_factor_rank",
    ):
        candidate_stats = evaluation["strategies"][candidate]
        gate = {
            "rule": "只有候选在两个已指定开发期、5bp与10bp成本下均高于固定基线、SPY和QQQ才通过开发筛选；留出期不参与筛选。",
            "periods": {
                period: {
                    "baseline_cagr_5bp": evaluation["strategies"][PRIMARY_STRATEGY][period]["5bp"]["cagr"],
                    "candidate_cagr_5bp": candidate_stats[period]["5bp"]["cagr"],
                    "baseline_cagr_10bp": evaluation["strategies"][PRIMARY_STRATEGY][period]["10bp"]["cagr"],
                    "candidate_cagr_10bp": candidate_stats[period]["10bp"]["cagr"],
                    **{
                        f"{symbol}_cagr_{bps}bp": evaluation["benchmarks"][symbol][period][f"{bps}bp"]["cagr"]
                        for symbol in ("SPY", "QQQ")
                        for bps in (5, 10)
                    },
                }
                for period in ("开发期一", "开发期二")
            },
        }
        gate["passes_both_development_periods"] = all(
            all(
                gate["periods"][period]["candidate_cagr_5bp"] > gate["periods"][period][f"{benchmark}_cagr_5bp"]
                for benchmark in ("baseline", "SPY", "QQQ")
            )
            for period in ("开发期一", "开发期二")
        )
        gate["passes_all_development_cost_cases"] = all(
            all(
                gate["periods"][period][f"candidate_cagr_{bps}bp"]
                > gate["periods"][period][f"{benchmark}_cagr_{bps}bp"]
                for benchmark in ("baseline", "SPY", "QQQ")
            )
            for period in ("开发期一", "开发期二")
            for bps in (5, 10)
        )
        gate["passes_strict_50_percent_both_development_periods"] = all(
            candidate_stats[period][f"{bps}bp"]["cagr"] > 0.5
            for period in ("开发期一", "开发期二")
            for bps in (5, 10)
        )
        if candidate == "quality_gate_momentum":
            gate["interpretation"] = "候选由已查看多轮的开发期结果启发；通过开发期门槛仅作探索性筛选，不构成独立样本外验证。"
        if candidate == "growth_replacement_momentum":
            gate["interpretation"] = "将 ROA 分位替换为营收增长加速度分位；仅用于检验成长因子替换，开发期结果不构成独立样本外验证。"
        if candidate == "gross_profitability_momentum":
            gate["interpretation"] = "盈利质量与12减1月动量各占50%；毛利/资产仅使用当时已申报数据且财报日期相差不超过60日。该候选受学术因子研究启发，开发期筛选不构成独立样本外验证。"
        if candidate == "factor_ic_groups_dynamic":
            gate["interpretation"] = (
                "将财务分位汇总为质量、成长、投资三组，并单列12减1月动量；每月只使用已成熟的过去36个月组内排名信息系数，"
                "至少24个月后启用正IC倾斜，再以50%等权收缩。开发期仅作探索筛选，已看留出期不参与判断。"
            )
        if candidate == "operating_asset_momentum":
            gate["interpretation"] = "营业利润/资产与12减1月动量各占50%；财务日期必须对齐，使用已申报TTM数据。"
        if candidate == "fundamental_momentum_market_guard":
            gate["interpretation"] = "保持基线选股不变；仅在月度调仓日根据SPY前一交易日的12减1月收益调整总敞口，低于0时减至50%，其余为100%。"
        if candidate == "fundamental_momentum_buffer":
            gate["interpretation"] = "基本面与动量排名不变；旧仓当前排名仍在前134名时保留其实际权重，新入选股票只使用剩余现金建仓；单股权重受1.99%硬上限约束，组合不加杠杆。"
        if candidate == "ocf_asset_momentum":
            gate["interpretation"] = "经营现金流TTM/资产与12减1月动量各占50%；不依赖资本开支标签，财务日期必须对齐且只使用已申报数据。"
        if candidate == "fcf_asset_momentum":
            gate["interpretation"] = "自由现金流/资产与12减1月动量各占50%；经营现金流减资本开支，使用已申报TTM数据。"
        if candidate == "low_asset_growth_momentum":
            gate["interpretation"] = "最近可用财报的年化总资产增长率取反排名，再与12减1月动量各占50%；信号只使用已披露数据。"
        if candidate == "profitability_investment_momentum":
            gate["interpretation"] = "毛利/资产、营业利润/资产、自由现金流/资产、低资产增长四项等权；至少三项可用后再与12减1月动量等权。"
        if candidate == "independent_investment_momentum":
            gate["interpretation"] = "每月先将低资产增长横截面分位对12减1月动量分位做线性残差化，再将残差分位与动量分位各占50%；用于检验低投资因子是否提供独立于动量的增量信息，不参与模型自动择优。"
        if candidate == "net_income_growth_momentum":
            gate["interpretation"] = "将ROA排名替换为仅使用当时已申报、TTM优先且必要时回退年报同比的净利润增长排名，再与12减1月动量各占50%；这是利润增长代理，不是分析师盈利预期差，开发期筛选不构成独立样本外验证。"
        if candidate == "net_income_change_asset_momentum":
            gate["interpretation"] = "将ROA排名替换为（当前可得TTM净利润－一年前可得TTM净利润）/同一报告期已申报总资产，允许负利润基期；只有净利润期间相隔365±45天且与资产负债表日相差不超过60天才计入，再与12减1月动量各占50%。"
        if candidate == "hgb_factor_rank":
            gate["interpretation"] = "每月只用已成熟的过去横截面标签重训浅层梯度提升排名器；训练前回退至固定财务与动量排序。"
        if candidate == "momentum_median_gate":
            gate["interpretation"] = "本地提出的单参数候选：保留固定财务与动量排序，只剔除动量横截面排名低于中位数的股票；不使用留出期选型。"
        development_gates[candidate] = gate
    max_weight = MAX_WEIGHT
    result = {
        "model": "SEC 财报基本面与动量研究，含盈利能力、现金流、投资及盈利改善候选",
        "version": "FM-RANK-3.27",
        "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "target": {"cagr": 0.5, "strictly_greater_than": True},
        "parameters": {
            "holding_limit": MAX_POSITIONS,
            "max_position_weight": MAX_WEIGHT,
            "hard_post_trade_open_weight_cap": DAILY_WEIGHT_CAP,
            "primary_strategy": PRIMARY_STRATEGY,
            "rebalance": "信号只使用前一交易日收盘与此前已申报财报；当月首个交易日开盘调仓，当日先计隔夜涨跌，再按开盘成交，随后计开盘至收盘涨跌",
            "information_lag_sessions": 1,
            "filing_date_policy": "SEC companyfacts 仅含申报日期、不含盘中时间；只使用早于信号日的申报数据，同日申报从下一交易日起纳入。",
            "features": list(FEATURES),
            "financial_alias_handling": "合并同一概念的 SEC XBRL 别名，按开始日、结束日、申报日与表单去重并优先保留别名顺序；避免按全档案记录数量选单一标签而截断后续年度数据。",
            "gross_profitability_candidate": "毛利/总资产与12减1月动量各按横截面分位计50%；财报未申报、日期不匹配或数据缺失时不纳入该候选排序。",
            "accounting_factor_candidates": {
                "operating_asset_momentum": "营业利润TTM/资产，与12减1月动量各50%。",
                "ocf_asset_momentum": "经营现金流TTM/资产，与12减1月动量各50%。",
                "fcf_asset_momentum": "自由现金流TTM/资产，与12减1月动量各50%。",
                "low_asset_growth_momentum": "点时总资产年增长率取反排名，与12减1月动量各50%。",
                "profitability_investment_momentum": "毛利/资产、营业利润/资产、自由现金流/资产、低资产增长四项等权；至少三项有效，再与12减1月动量各50%。",
                "independent_investment_momentum": "每月将低资产增长分位对动量分位线性残差化，再与动量分位各50%。",
                "net_income_growth_momentum": "将ROA排名替换为净利润增长排名（TTM优先、必要时回退年报同比）；其余基本面因子按可用值等权，再与12减1月价格动量各50%，仅使用当时已申报数据。",
                "net_income_change_asset_momentum": "将ROA排名替换为（当前可得TTM净利润－一年前可得TTM净利润）/同一报告期已申报总资产，允许负利润基期；财务期间必须相隔365±45天且与资产负债表日相差不超过60天，再与12减1月价格动量各50%。",
            },
            "momentum_median_gate_candidate": "固定基本面与动量复合排序，仅保留12减1月动量横截面分位不低于0.50的股票；最多持有67只，不足部分持有现金。",
            "minimum_share_price_usd": MIN_SHARE_PRICE,
            "minimum_average_dollar_volume_usd": MIN_AVERAGE_DOLLAR_VOLUME,
            "liquidity_lookback_sessions": 20,
            "ridge_alpha": RIDGE_ALPHA,
            "minimum_training_months": TRAINING_MIN_MONTHS,
            "dynamic_ic_window_months": DYNAMIC_IC_WINDOW,
            "dynamic_ic_minimum_months": DYNAMIC_IC_MIN_MONTHS,
            "dynamic_ic_shrinkage": 0.5,
            "dynamic_factor_groups": {
                group: list(features) for group, features in DYNAMIC_FACTOR_GROUPS.items()
            },
            "cost_bps_each_way": list(REBALANCE_COSTS_BPS),
            "price_return_basis": "嘉信行情开盘价与收盘价；未包含股息再投资",
            "price_gap_policy": "超过5个缺报价交易日或相邻收盘价比值超过11倍/低于1/11时，标记未核实断点；断点不进入动量窗口和训练标签，持仓跨越断点则单独记录并判定收益路径完整性未通过。",
            "portfolio_accounting": "旧持仓先按前收至开盘的隔夜涨跌漂移；开盘裁剪与调仓成本在盘中收益前扣除；再按开盘至收盘收益计值，收盘裁剪成本在当日收益后扣除。",
            "market_guard_candidate": "基线选股不变；月度调仓时若SPY的12减1月收益低于0，将可成交目标敞口缩至50%，否则为100%。",
            "turnover_buffer_candidate": "只对基线基本面与动量排序使用固定2N持仓缓冲：旧仓当前排名不差于134名时保留实际权重；新入选股票按1/67权重目标仅用剩余现金建仓；单股仍受1.99%硬上限，组合不加杠杆。",
            "group_ic_dynamic_candidate": "质量、成长、投资、动量四组各自对当时可用的财务分位取均值；每组权重为等权50%加上过去最多36个月已成熟的正排名IC分配50%，历史不足24个月时不作正IC倾斜。排序须有质量组和动量组数据；其他可用组按权重重新归一。",
        },
        "data_quality": {
            "grade": "探索性研究",
            "price_source": "嘉信官方日线",
            "fundamental_source": "SEC companyfacts 官方申报数据",
            "price_start": calendar[0].isoformat(),
            "price_end": latest_day.isoformat(),
            "price_sessions": len(calendar),
            "current_stock_universe": len(symbols),
            "sec_cik_match": len(symbol_ciks),
            "fundamental_tickers_with_history": len(fundamentals_found),
            "point_in_time_universe": False,
            "delisted_return_data": False,
            "issuer_price_history_boundary": {
                "method": "最早可识别的 SEC 10-K、10-Q、20-F 或 40-F 财务事实申报日；这是保守代理，不是精确上市日。",
                **price_audit,
            },
            "held_position_return_coverage": missing_return_audit,
            "missing_open_position_audit": simulation["missing_open_audit"][PRIMARY_STRATEGY],
            "held_position_price_break_audit": simulation["held_price_break_audit"][PRIMARY_STRATEGY],
            "held_position_price_break_count_all_strategies": {
                strategy: len(events)
                for strategy, events in simulation["held_price_break_audit"].items()
            },
            "selection_diagnostics": selection_diagnostics,
            "reasons": [
                "SEC 财报按申报日期点时读取；历史行情仅含当前嘉信代码清单，存在幸存者偏差。",
                "SEC companyfacts 不含申报盘中时间，因此同日申报数据保守延后至下一交易日纳入。",
                "个股价格序列在该发行人最早可识别财务申报日前截断；该日期只是保守代理，不能解决全部历史代码复用。",
                "嘉信历史开盘价与收盘价未计入股息再投资；策略和 SPY/QQQ 比较均为价格收益。",
                "持仓缺少开盘价时不假设可以卖出；仓位按可用价格估值并冻结，直到恢复可成交报价。",
                "超过5个缺报价交易日或相邻收盘价比值超过11倍/低于1/11的区间均标记为未核实价格断点；断点前的行情不进入12减1月动量窗口，横截面训练标签跨越断点时剔除。",
                "若策略在未核实断点发生时仍持仓，完整持仓收益路径无法由当前数据确认；该策略回测的数据完整性门槛判定失败，需先核实公司行动或证券身份。",
                "每日开盘与收盘对有报价的超限持仓裁剪至1.99%；隔夜跳空后的开盘前权重和盘中峰值仍可能短暂超过2%，日线无法重建盘中路径。",
                "没有完整退市股历史回报；本结果是探索性研究，不代表未来收益或模型验收通过。",
                "财务质量门槛候选是在反复查看相同开发期结果后提出；开发期通过只作筛选，不是独立样本外验证。",
                "持仓缓冲候选在已反复查看的开发期上只作一次探索性比较；结果不构成独立样本外验证。",
                "没有可靠的点时行业分类；财务因子使用全市场横截面排名，未声称已完成行业中性化。",
            ],
        },
        "method": {
            "historical_selection": "固定基线按基本面均值与十二减一月动量各 50% 排序；增长加速度候选在财务侧加入当期与一年前可得 TTM 营收增长之差，再与动量各 50% 排序。",
            "quality_gate_hypothesis": "本地提出的研究假设；四项基本面特征均有值且合成百分位至少0.50、十二减一月动量百分位至少0.50才入选，合格股票按动量百分位排序，最多持有67只，不足部分保留现金、不回填。",
            "growth_replacement_hypothesis": "本地提出的研究假设；可用历史行业分类不足，因此仅将 ROA 分位替换为营收增长加速度分位，其他条件、等权排名框架与动量权重不变。",
            "momentum_median_gate_hypothesis": "本地提出的单参数研究假设；保留固定财务与动量排序，剔除12减1月动量横截面分位低于0.50的股票，不引入新数据或其他参数。",
            "external_research_assistant": "DeepSeek以非思考模式审阅匿名开发期A/B汇总，提出三项可证伪研究假设；不生成信号，模型训练、排名与回测均由本地代码执行。",
            "deepseek_research_hypotheses": [
                "比较经营现金流/资产与自由现金流/资产在两开发段的IC和分组单调性，判断现金流因子的增量稳定性。",
                "控制动量暴露后检验低资产增长项，判断其开发段B优势是否独立于动量且方向稳定。",
                "在相同单股权重约束下分解因子组合与基准的换手率及成本拖累，检验交易成本能否解释基准差距。",
            ],
            "deepseek_turnover_buffer_review": {
                "model": "deepseek-flash",
                "cost_usd": 0.001136,
                "decision": "不建议据此直接采纳；仅允许一次固定规格探索性测试，两个开发期均不优于基线或QQQ即拒绝。",
                "scope": "匿名的开发期聚合收益与持仓缓冲假设；不含证券代码、账户信息或交易信号。",
                "result_file": "research/results/deepseek_buffer_review_v27.json",
            },
            "candidate_validation_rule": "只有候选在两个开发期、5bp与10bp成本下均高于固定基线、SPY和QQQ才通过筛选；已看过的末段只作诊断，不参与筛选。",
            "candidate_selection_caveat": "候选在多轮查看同一开发期结果之后提出并筛选；通过门槛不等于独立有效，完整历史与已看过末段只作诊断。",
            "idle_cash_return_assumption": "未投资资金的收益按0计算，不计无风险利息。",
            "cost_assumption": "每边5/10个基点为滑点压力假设；主策略另逐票估算历史线上股票佣金和SEC/FINRA参考费，参考费不等于嘉信Industry Fee实际账单。订单费模拟按10万美元初始本金。",
            "dynamic_factor_rule": "动态候选使用过去最多36个已成熟月度横截面信息系数；至少24个月后启用，正信息系数权重向50/50收缩50%。",
            "dynamic_training": "动态岭回归只作为对照项；主策略不使用未来收益训练，也不由语言模型生成交易方向。",
            "hgb_training_rule": "梯度提升候选每月使用最多36个已成熟月度横截面滚动重训，标签为调仓日开盘至未来第21个交易日收盘的横截面收益百分位；使用6个点时财务/动量分位，浅树、每叶至少200个样本、L2=10；满足18个训练月和1000条样本前回退固定基本面与动量排序。",
            "liquidity_filter": "信号日前收盘价至少 5 美元，过去 20 个交易日平均成交额至少 500 万美元。",
            "position_sizing": "月度调仓目标最多持有67只、每只1/67约1.4925%，不使用杠杆；每日开盘和收盘在报价可用时将超限持仓减至1.99%，超出部分转为现金且计入交易成本。缺少对应报价时无法执行裁剪。",
            "position_weight_drift": "隔夜跳空可能使开盘前权重短暂超过2%，有开盘报价时在开盘裁剪；盘中最高权重无法由日线重建，收盘时对超限仓位再裁剪。",
            "universe_parse_count": parsed,
            "rebalance_count": len(panels),
            "latest_ridge_fit": simulation["last_ridge_fit"].isoformat() if simulation["last_ridge_fit"] else None,
            "latest_hgb_fit": simulation["last_hgb_fit"].isoformat() if simulation["last_hgb_fit"] else None,
            "latest_ridge_features": list(FEATURES),
            "dynamic_factor_weights": simulation["dynamic_weight_history"],
            "dynamic_factor_group_weights": simulation["dynamic_group_weight_history"],
            "market_guard_exposure": simulation["market_guard_history"],
            "quality_gate_coverage": simulation["quality_gate_coverage"],
            "gross_profitability_coverage": simulation["gross_profitability_coverage"],
            "accounting_factor_coverage": simulation["factor_candidate_coverage"],
        },
        "comparison": evaluation,
        "backtest_kernel": {
            "version": "OPEN-EXEC-3",
            "weight_drift_enabled": True,
            "open_close_risk_clip_enabled": True,
            "turnover_reference": "先计前收至开盘的隔夜涨跌，在开盘按实际持仓权重裁剪并调仓；盘中按开盘至收盘收益计值，收盘超限裁剪；两处交易成本分别计入对应时点",
            "legacy_equal_weight_results_valid": False,
            "legacy_invalidation_reason": "v13及更早版把收盘后计算的成交按同一收盘价执行，存在时序偏差；只用于审计，不用于评估或选型。",
        },
        "position_weight_audit": {
            "max_daily_close_weight_by_strategy": simulation["max_daily_close_weight"],
            "max_pre_trade_open_weight_by_strategy": simulation["max_pre_trade_open_weight"],
            "max_post_trade_open_weight_by_strategy": simulation["max_post_trade_open_weight"],
            "hard_post_trade_open_weight_cap": DAILY_WEIGHT_CAP,
            "max_weight_measurement": "分别记录开盘交易前、开盘交易后和收盘权重；开盘与收盘有报价时裁剪至1.99%，开盘前跳空以及盘中峰值不受日线数据控制。",
        },
        "development_candidate_gates": development_gates,
        "buffer_allocation_history": simulation["buffer_allocation_history"],
        "quality_gate_candidate_diagnostic": {
            "full_period_5bp": quality_candidate_full["5bp"],
            "known_holdout_5bp": quality_candidate_holdout["5bp"],
            "benchmarks_full_period_5bp": quality_benchmarks_full,
            "benchmarks_known_holdout_5bp": quality_benchmarks_holdout,
            "full_period_cagr_gt_50_percent": quality_candidate_full["5bp"]["cagr"] > 0.5,
            "full_period_beats_spy": quality_candidate_full["5bp"]["cagr"] > quality_benchmarks_full["SPY"],
            "full_period_beats_qqq": quality_candidate_full["5bp"]["cagr"] > quality_benchmarks_full["QQQ"],
            "known_holdout_is_fresh": False,
            "interpretation": "仅供诊断；该区间已被查看，不能用于选择或宣称样本外通过。",
        },
        "growth_replacement_candidate_diagnostic": {
            "full_period_5bp": growth_candidate_full["5bp"],
            "known_holdout_5bp": growth_candidate_holdout["5bp"],
            "benchmarks_full_period_5bp": quality_benchmarks_full,
            "benchmarks_known_holdout_5bp": quality_benchmarks_holdout,
            "full_period_cagr_gt_50_percent": growth_candidate_full["5bp"]["cagr"] > 0.5,
            "full_period_beats_spy": growth_candidate_full["5bp"]["cagr"] > quality_benchmarks_full["SPY"],
            "full_period_beats_qqq": growth_candidate_full["5bp"]["cagr"] > quality_benchmarks_full["QQQ"],
            "known_holdout_is_fresh": False,
            "interpretation": "只用于检验 ROA 分位替换为营收增长加速度分位；已查看留出段不能用于选择或宣称样本外通过。",
        },
        "hgb_candidate_diagnostic": {
            "full_period_5bp": hgb_candidate_full["5bp"],
            "known_holdout_5bp": hgb_candidate_holdout["5bp"],
            "benchmarks_full_period_5bp": quality_benchmarks_full,
            "benchmarks_known_holdout_5bp": quality_benchmarks_holdout,
            "full_period_cagr_gt_50_percent": hgb_candidate_full["5bp"]["cagr"] > 0.5,
            "full_period_beats_spy": hgb_candidate_full["5bp"]["cagr"] > quality_benchmarks_full["SPY"],
            "full_period_beats_qqq": hgb_candidate_full["5bp"]["cagr"] > quality_benchmarks_full["QQQ"],
            "known_holdout_is_fresh": False,
            "interpretation": "只使用财务与动量因子的非线性滚动排名候选；已查看留出段仅作诊断。",
        },
        "gross_profitability_momentum_candidate_diagnostic": {
            "full_period_5bp": gross_profitability_candidate_full["5bp"],
            "full_period_10bp": gross_profitability_candidate_full["10bp"],
            "known_holdout_5bp": gross_profitability_candidate_holdout["5bp"],
            "known_holdout_10bp": gross_profitability_candidate_holdout["10bp"],
            "development_periods": {
                period: evaluation["strategies"]["gross_profitability_momentum"][period]
                for period in ("开发期一", "开发期二")
            },
            "benchmarks_full_period_5bp": quality_benchmarks_full,
            "benchmarks_known_holdout_5bp": quality_benchmarks_holdout,
            "coverage": simulation["gross_profitability_coverage"],
            "known_holdout_is_fresh": False,
            "interpretation": "仅作研究诊断；已看过的留出期不用于选择、调参或宣称样本外通过。",
        },
        "accounting_factor_candidate_diagnostics": {
            strategy: {
                "full_period_5bp": evaluation["strategies"][strategy]["全区间"]["5bp"],
                "full_period_10bp": evaluation["strategies"][strategy]["全区间"]["10bp"],
                "development_periods": {
                    period: evaluation["strategies"][strategy][period]
                    for period in ("开发期一", "开发期二")
                },
                "known_holdout_5bp": evaluation["strategies"][strategy]["留出期"]["5bp"],
                "known_holdout_10bp": evaluation["strategies"][strategy]["留出期"]["10bp"],
                "coverage": simulation["factor_candidate_coverage"][strategy],
                "known_holdout_is_fresh": False,
                "interpretation": (
                    "利润变化/资产与动量候选；纳入亏损改善，且对齐两期净利润与同期资产。"
                    "开发期仅用于探索筛选，已看留出期只作诊断。"
                    if strategy == "net_income_change_asset_momentum"
                    else "净利润增长与动量候选；增长指标是TTM优先、必要时回退年报同比的点时代理。"
                    if strategy == "net_income_growth_momentum"
                    else "基于盈利能力与投资因子研究的预先固定低复杂度代理；开发期仅用于探索筛选，已看留出期只作诊断。"
                ),
            }
            for strategy in factor_candidate_ids
        },
        "primary_full_period": all_stats,
        "final_test": {
            "metrics": holdout_stats,
            "is_fresh": False,
            "label": "使用已查看过的历史区间作诊断，不是全新留出期；主策略已改为基本面与动量复合排名",
        },
        "target_check": {
            "holdout_cagr_gt_50_percent": holdout_stats.get("cagr", -1) > 0.5,
            "holdout_beats_spy": holdout_stats.get("cagr", -1) > (benchmark_holdout["SPY"] or -1),
            "holdout_beats_qqq": holdout_stats.get("cagr", -1) > (benchmark_holdout["QQQ"] or -1),
            "benchmarks_holdout_cagr": benchmark_holdout,
            "rebalance_target_weight_below_2_percent": max_weight < 0.02,
            "max_post_trade_open_weight_below_2_percent": simulation["max_post_trade_open_weight"][PRIMARY_STRATEGY] < 0.02,
            "max_daily_close_weight_below_2_percent": simulation["max_daily_close_weight"][PRIMARY_STRATEGY] < 0.02,
            "max_pre_trade_open_weight": simulation["max_pre_trade_open_weight"][PRIMARY_STRATEGY],
            "overnight_gap_can_exceed_2_percent": simulation["max_pre_trade_open_weight"][PRIMARY_STRATEGY] >= 0.02,
            "price_path_integrity_pass": not simulation["held_price_break_audit"][PRIMARY_STRATEGY],
            "held_unverified_price_break_count": len(simulation["held_price_break_audit"][PRIMARY_STRATEGY]),
            "fresh_holdout": False,
        },
        "net_income_growth_candidate_diagnostic": {
            "full_period_5bp": evaluation["strategies"]["net_income_growth_momentum"]["全区间"]["5bp"],
            "full_period_10bp": evaluation["strategies"]["net_income_growth_momentum"]["全区间"]["10bp"],
            "development_periods": {
                period: evaluation["strategies"]["net_income_growth_momentum"][period]
                for period in ("开发期一", "开发期二")
            },
            "known_holdout": evaluation["strategies"]["net_income_growth_momentum"]["留出期"],
            "known_holdout_is_fresh": False,
            "coverage": simulation["factor_candidate_coverage"]["net_income_growth_momentum"],
            "passes_strict_50_percent_both_development_periods": development_gates["net_income_growth_momentum"]["passes_strict_50_percent_both_development_periods"],
            "interpretation": "严格50%只按两个开发期、5bp与10bp四个情形逐一检查；这不是未触碰留出期的最终验收。",
        },
        "limitations": [
            "当前代码清单不是历史时点股票池，且没有完整退市回报；结果存在幸存者偏差，不足以作为最终验收。",
            "该历史期间和市场基准曾在旧模型研究中被查看；此区间不作为从未接触的全新市场留出样本。",
            "SEC 首份可识别财务申报日仅用于防止动量窗口使用更早的同代码旧证券价格，不等于实际上市日，也无法恢复完整历史证券身份。",
            "没有可靠的点时行业分类；财务因子使用全市场横截面排名，未声称已完成行业中性化。",
            "SEC companyfacts 是申报事实数据，不包含管理层指引或逐字财报文本；不调用 DeepSeek 生成历史交易决策。",
            "DeepSeek对匿名开发期摘要的首个请求返回空内容；改为非思考模式后取得三项研究假设。它未生成信号，候选仍由本地代码回测。",
            "未核实价格断点若与持仓重叠，会使该回测价格路径完整性未通过；需要核验对应公司行动或证券身份后才能解释相关收益。",
            "本地提出的行业内增长排名假设因缺少点时行业分类未实现；本轮检验宽基市场趋势仅调整组合总敞口的风险覆盖。",
        ],
    }
    RESULTS.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    development_periods = ("开发期一", "开发期二")
    development_strategies = (PRIMARY_STRATEGY, "fundamental_momentum_buffer")
    print(json.dumps({
        "result_path": str(OUTPUT),
        "price_range": [calendar[0].isoformat(), latest_day.isoformat()],
        "market_symbols": len(symbols),
        "sec_matches": len(symbol_ciks),
        "fundamental_symbols": len(fundamentals_found),
        "development_results": {
            strategy: {
                period: {
                    f"{bps}bp": evaluation["strategies"][strategy][period][f"{bps}bp"]
                    for bps in REBALANCE_COSTS_BPS
                }
                for period in development_periods
            }
            for strategy in development_strategies
        },
        "development_benchmarks": {
            symbol: {
                period: {
                    f"{bps}bp": evaluation["benchmarks"][symbol][period][f"{bps}bp"]
                    for bps in REBALANCE_COSTS_BPS
                }
                for period in development_periods
            }
            for symbol in ("SPY", "QQQ")
        },
        "buffer_schwab_fee_estimates": {
            period: evaluation["schwab_order_fee_estimates"]["strategies"]["fundamental_momentum_buffer"][period]
            for period in development_periods
        },
        "buffer_allocation_rebalances": len(simulation["buffer_allocation_history"]),
        "development_candidate_gates": development_gates,
    }, ensure_ascii=False))
    return OUTPUT


def run_development() -> Path:
    if OUTPUT.exists():
        raise RuntimeError("隔离实验结果已存在，停止覆盖")
    if not ARCHIVE.exists():
        raise RuntimeError("缺少 SEC companyfacts 批量档案")

    market, source_counts = base.load_market()
    calendar = [row["date"] for row in market["SPY"] if HISTORY_START <= row["date"] <= date(2023, 12, 31)]
    if not calendar or calendar[-1] > date(2023, 12, 31):
        raise RuntimeError("隔离行情时间范围超出开发期")
    eligible_symbols = _eligible_stock_symbols()
    symbols = (set(market) & eligible_symbols) - {"SPY", "QQQ"}
    market = {
        ticker: [row for row in rows if row["date"] <= date(2023, 12, 31)]
        for ticker, rows in market.items()
        if ticker in symbols or ticker in {"SPY", "QQQ"}
    }
    ticker_map = _read_ticker_map()
    symbol_ciks = {ticker: ticker_map[ticker] for ticker in symbols if ticker in ticker_map}
    with zipfile.ZipFile(ARCHIVE) as archive:
        archive_names = {Path(name).stem.upper(): name for name in archive.namelist()}
        rebalance_indices = _monthly_positions(calendar)
        raw_by_day = {index: {} for index in rebalance_indices}
        fundamentals_found = set()
        first_report_dates = {}
        for ticker, cik in symbol_ciks.items():
            member = archive_names.get(f"CIK{cik:010d}")
            if member is None:
                continue
            series = _company_series(json.loads(archive.read(member)))
            first_report = _first_public_filing(series)
            if first_report:
                first_report_dates[ticker] = first_report
            for index in rebalance_indices:
                metrics = _company_metrics(series, calendar[index - 1])
                if metrics:
                    raw_by_day[index][ticker] = metrics
                    fundamentals_found.add(ticker)

    opens, closes, daily_returns, dollar_volumes, _price_audit, price_breaks = _market_prices(
        market, calendar, first_report_dates
    )
    panels = {
        index: _features_at_date(raw, closes, dollar_volumes, index, price_breaks)
        for index, raw in raw_by_day.items()
    }
    labels = {
        index: _label_date(panel, opens, closes, index, price_breaks)
        for index, panel in panels.items()
    }
    simulation = _simulate(market, calendar, opens, closes, daily_returns,
                           list(panels), panels, labels, price_breaks)
    evaluation = _evaluate(simulation["daily"], market, calendar, opens, closes)
    periods = tuple(WINDOWS)
    strategies = (PRIMARY_STRATEGY, "fundamental_momentum_buffer")
    fee_results = evaluation["schwab_order_fee_estimates"]["strategies"]
    result = {
        "experiment": "FM-RANK-3.27-top50-dev-only",
        "data_cutoff": "2023-12-31",
        "price_data_source_counts": source_counts,
        "market_symbol_count": len(symbols),
        "sec_match_count": len(symbol_ciks),
        "fundamental_symbol_count": len(fundamentals_found),
        "parameters": {
            "holding_limit": MAX_POSITIONS,
            "target_weight_per_stock": MAX_WEIGHT,
            "maximum_target_exposure": MAX_POSITIONS * MAX_WEIGHT,
            "primary_strategy": PRIMARY_STRATEGY,
            "rebalance": "保留 v31 月度调仓和基本面/12减1月动量排序，只改变持仓数与单股目标权重",
            "price_return_basis": "嘉信拆股复权收盘价；不含股息再投资",
            "development_periods_only": list(periods),
        },
        "development_results": {
            strategy: {
                period: {
                    f"{bps}bp": evaluation["strategies"][strategy][period][f"{bps}bp"]
                    for bps in REBALANCE_COSTS_BPS
                }
                for period in periods
            }
            for strategy in strategies
        },
        "development_benchmarks": {
            symbol: {
                period: {
                    f"{bps}bp": evaluation["benchmarks"][symbol][period][f"{bps}bp"]
                    for bps in REBALANCE_COSTS_BPS
                }
                for period in periods
            }
            for symbol in ("SPY", "QQQ")
        },
        "schwab_fee_adjusted_results": {
            strategy: {
                period: fee_results[strategy][period]
                for period in periods
            }
            for strategy in strategies
        },
        "position_weight_audit": {
            "max_post_trade_open_weight": simulation["max_post_trade_open_weight"][PRIMARY_STRATEGY],
            "max_daily_close_weight": simulation["max_daily_close_weight"][PRIMARY_STRATEGY],
            "max_pre_trade_open_weight": simulation["max_pre_trade_open_weight"][PRIMARY_STRATEGY],
        },
    }
    OUTPUT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False))
    return OUTPUT


if __name__ == "__main__":
    run_development()
