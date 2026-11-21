"""点时标普500财务与动量策略实验。"""

from __future__ import annotations

import csv
import hashlib
import json
import sys
import zipfile
from collections import defaultdict
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.append(str(ROOT / ".runtime" / "audit-venv" / "Lib" / "site-packages"))
sys.path.insert(0, str(ROOT / "research"))

import duckdb
import numpy as np
import pandas as pd

import fundamental_momentum_backtest as fundamentals
from data_layer.guard import (
    SAMPLE_END,
    assert_payload_dates,
    ensure_glob_max,
    ensure_parquet_max,
    ensure_price_dataset,
    reject_holdout,
)

EXPERIMENT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data_clean" / "pre2025"
FINSABER_GLOB = str(ROOT / ".runtime" / "finsaber_v2_price" / "*.parquet")
COMPANYFACTS = DATA_DIR / "companyfacts.zip"
PROTOCOL_FILE = EXPERIMENT / "protocol.json"
DATA_START = date(1995, 1, 1)
FIRST_SIGNAL = date(2010, 1, 1)
POSITIONS = 50
WEIGHT_CAP = 0.0199
MIN_HISTORY = 240
MAX_GAP = 6
FEES_BPS = (5, 10)
DEV_START = date(2011, 1, 1)
DEV_END = date(2020, 12, 31)
FINAL_START = date(2021, 1, 1)
FINAL_END = date(2024, 12, 31)


def normalize_symbol(value: str) -> str:
    return value.strip().upper().replace(".", "-").replace("/", "-")


def digest(path: Path) -> str:
    value = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            value.update(block)
    return value.hexdigest()


def read_protocol() -> dict:
    return json.loads(PROTOCOL_FILE.read_text(encoding="utf-8"))


def load_prices(data_end: date, max_date: date | None = None) -> tuple[list[date], pd.DataFrame, dict, set, dict]:
    limit = SAMPLE_END if max_date is None else max_date
    if data_end > limit:
        raise ValueError(f"price window {data_end.isoformat()} is after {limit.isoformat()}")
    ensure_price_dataset(DATA_DIR, limit)
    connection = duckdb.connect()
    raw = connection.execute(
        """
        SELECT CAST(date AS DATE) AS day, upper(ticker) AS ticker,
               close, adj_close, source
        FROM read_parquet(?)
        WHERE date >= ? AND date <= ? AND close > 0 AND adj_close > 0
        """,
        [str(DATA_DIR / "prices.parquet"), DATA_START.isoformat(), data_end.isoformat()],
    ).df()
    connection.close()
    raw["day"] = pd.to_datetime(raw["day"]).dt.date
    raw["ticker"] = raw["ticker"].map(normalize_symbol)
    duplicates = int(raw.duplicated(["day", "ticker"]).sum())
    if duplicates:
        raise ValueError(f"价格档案存在重复证券日记录：{duplicates}")

    with (DATA_DIR / "no_trade_days.csv").open("r", newline="", encoding="utf-8") as handle:
        no_trade = {
            (normalize_symbol(row["ticker"]), date.fromisoformat(row["date"]))
            for row in csv.DictReader(handle)
            if date.fromisoformat(row["date"]) <= data_end
        }
    raw["actual_trade"] = [
        (symbol, day) not in no_trade
        for symbol, day in zip(raw["ticker"], raw["day"])
    ]
    raw.loc[~raw["actual_trade"], "adj_close"] = np.nan

    spy = raw.loc[raw["ticker"] == "SPY"]
    calendar = sorted(spy["day"].drop_duplicates().tolist())
    if len(calendar) < 300:
        raise ValueError("SPY交易日历不足，无法生成一年动量信号")
    panel = raw.pivot(index="day", columns="ticker", values="adj_close").reindex(calendar)
    benchmark_prices = {
        name: panel[name].dropna().astype(float)
        for name in ("SPY", "QQQ")
        if name in panel.columns
    }
    if set(benchmark_prices) != {"SPY", "QQQ"}:
        raise ValueError("点时价格档案缺少SPY或QQQ基准")

    source_counts = raw["source"].value_counts().to_dict()
    audit = {
        "rows": int(len(raw)),
        "symbols": int(raw["ticker"].nunique()),
        "duplicates": duplicates,
        "first_session": min(calendar).isoformat(),
        "last_session": max(calendar).isoformat(),
        "no_trade_rows_excluded_from_tradable_prices": int(raw["actual_trade"].eq(False).sum()),
        "source_row_counts": {str(key): int(value) for key, value in source_counts.items()},
    }
    return calendar, panel, benchmark_prices, no_trade, audit


def month_end_sessions(calendar: list[date], data_end: date) -> list[date]:
    return [
        day for index, day in enumerate(calendar)
        if day >= FIRST_SIGNAL and day <= data_end
        and index + 1 < len(calendar)
        and (calendar[index + 1].year, calendar[index + 1].month) != (day.year, day.month)
    ]


def load_memberships(signal_days: list[date], max_date: date | None = None) -> tuple[dict, dict]:
    limit = SAMPLE_END if max_date is None else max_date
    if any(day > limit for day in signal_days):
        raise ValueError(f"membership request extends after {limit.isoformat()}")
    path = DATA_DIR / "membership_intervals.parquet"
    ensure_parquet_max(path, "start", limit)
    ensure_parquet_max(path, "end", limit)
    intervals = pd.read_parquet(path)
    intervals["ticker"] = intervals["ticker"].map(normalize_symbol)
    intervals["start"] = pd.to_datetime(intervals["start"]).dt.date
    intervals["end"] = pd.to_datetime(intervals["end"]).dt.date
    by_day = {}
    for day in signal_days:
        active = intervals.loc[
            (intervals["start"] <= day)
            & (intervals["end"].isna() | (intervals["end"] > day)),
            "ticker",
        ]
        by_day[day] = set(active)
    return by_day, {
        "interval_rows": int(len(intervals)),
        "unique_interval_tickers": int(intervals["ticker"].nunique()),
        "active_member_count_min": min(map(len, by_day.values())) if by_day else 0,
        "active_member_count_max": max(map(len, by_day.values())) if by_day else 0,
    }


def load_cik_map(signal_days: list[date], max_date: date | None = None) -> tuple[dict, dict]:
    limit = SAMPLE_END if max_date is None else max_date
    if any(day > limit for day in signal_days):
        raise ValueError(f"CIK map request extends after {limit.isoformat()}")
    ensure_glob_max(FINSABER_GLOB, "date", limit)
    values = ",".join(f"(DATE '{day.isoformat()}')" for day in signal_days)
    connection = duckdb.connect()
    frame = connection.execute(
        f"""
        WITH signal_days(day) AS (VALUES {values})
        SELECT CAST(p.date AS DATE) AS day,
               upper(replace(replace(CAST(p.symbol AS VARCHAR), '.', '-'), '/', '-')) AS symbol,
               lpad(regexp_replace(CAST(p.cik AS VARCHAR), '\\.0$', ''), 10, '0') AS cik
        FROM read_parquet(?) AS p
        JOIN signal_days AS s ON CAST(p.date AS DATE) = s.day
        WHERE p.cik IS NOT NULL
        """,
        [FINSABER_GLOB],
    ).df()
    connection.close()
    if frame.empty:
        return {}, {"mapped_symbol_days": 0, "ambiguous_symbol_days": 0}
    frame["day"] = pd.to_datetime(frame["day"]).dt.date
    frame["symbol"] = frame["symbol"].map(normalize_symbol)
    frame["cik"] = frame["cik"].astype(str).str.zfill(10)
    counts = frame.groupby(["day", "symbol"])["cik"].nunique()
    ambiguous = {key for key, count in counts.items() if count != 1}
    mapping = {}
    for row in frame.itertuples(index=False):
        key = (row.day, row.symbol)
        if key not in ambiguous:
            mapping[key] = str(row.cik).zfill(10)
    return mapping, {
        "mapped_symbol_days": len(mapping),
        "ambiguous_symbol_days": len(ambiguous),
    }


def load_sec_metrics(cik_map: dict, signal_days: list[date], max_date: date | None = None) -> tuple[dict, dict]:
    limit = SAMPLE_END if max_date is None else max_date
    if any(day > limit for day in signal_days):
        raise ValueError(f"companyfacts request extends after {limit.isoformat()}")
    reject_holdout(COMPANYFACTS)
    if not COMPANYFACTS.exists():
        raise FileNotFoundError("缺少本地SEC CompanyFacts档案")
    days_by_cik = defaultdict(set)
    for (day, _symbol), cik in cik_map.items():
        days_by_cik[cik].add(day)
    metrics_by_day_cik = {}
    found = 0
    with zipfile.ZipFile(COMPANYFACTS) as archive:
        names = {Path(name).stem.upper(): name for name in archive.namelist()}
        for cik, days in days_by_cik.items():
            member = names.get(f"CIK{cik}")
            if member is None:
                continue
            try:
                payload = json.loads(archive.read(member))
                assert_payload_dates(payload, limit)
                series = fundamentals._company_series(payload)
            except (json.JSONDecodeError, UnicodeDecodeError, ValueError):
                continue
            found += 1
            for day in sorted(days):
                metrics = fundamentals._company_metrics(series, day)
                if metrics:
                    metrics_by_day_cik[(day, cik)] = metrics
    return metrics_by_day_cik, {
        "mapped_ciks": len(days_by_cik),
        "sec_files_found": found,
        "financial_metric_points": len(metrics_by_day_cik),
        "signals_with_filing_cutoff": "filed < signal_date; period end <= signal_date",
    }


def rank(values: pd.Series) -> pd.Series:
    return values.rank(method="average", pct=True)


def make_targets(calendar: list[date], panel: pd.DataFrame, signal_days: list[date],
                 membership: dict, cik_map: dict, sec_metrics: dict,
                 stage: str) -> tuple[dict, dict]:
    price = panel.to_numpy(dtype=np.float64, copy=False)
    symbols = list(panel.columns)
    symbol_index = {symbol: index for index, symbol in enumerate(symbols)}
    day_index = {day: index for index, day in enumerate(calendar)}
    weights = read_protocol()["candidate_strategies"]
    targets = {name: {} for name in [*weights, "momentum_only"]}
    coverage = []

    for day in signal_days:
        index = day_index[day]
        momentum = {}
        for symbol in sorted(membership.get(day, set())):
            column = symbol_index.get(symbol)
            if column is None:
                continue
            history = price[index - 252:index + 1, column]
            if len(history) != 253 or np.isfinite(history).sum() < MIN_HISTORY:
                continue
            observed = np.flatnonzero(np.isfinite(history))
            if (len(observed) < 2 or np.diff(observed).max() > MAX_GAP
                    or not np.isfinite(history[-1]) or not np.isfinite(history[-22])
                    or not np.isfinite(history[0]) or history[0] <= 0):
                continue
            momentum[symbol] = float(history[-22] / history[0] - 1.0)

        if len(momentum) >= POSITIONS:
            momentum_rank = rank(pd.Series(momentum, dtype=float))
            targets["momentum_only"][day] = sorted(
                momentum_rank.index, key=lambda symbol: (-momentum_rank[symbol], symbol)
            )[:POSITIONS]

        rows = []
        for symbol, value in momentum.items():
            cik = cik_map.get((day, symbol))
            metrics = sec_metrics.get((day, cik)) if cik else None
            if not metrics or metrics.get("revenue_growth") is None:
                continue
            selected = {name: metrics.get(name) for name in (
                "operating_margin", "fcf_margin", "roa", "revenue_growth",
                "net_income_growth", "revenue_growth_acceleration",
            )}
            if not any(selected[name] is not None for name in (
                "operating_margin", "fcf_margin", "roa"
            )):
                continue
            rows.append({"symbol": symbol, "momentum": value, **selected})

        if len(rows) >= POSITIONS:
            frame = pd.DataFrame(rows).set_index("symbol").sort_index()
            ranks = frame.rank(method="average", pct=True)
            quality = ranks[["operating_margin", "fcf_margin", "roa"]].mean(axis=1, skipna=True)
            growth = ranks[["revenue_growth", "net_income_growth", "revenue_growth_acceleration"]].mean(
                axis=1, skipna=True
            )
            momentum_rank = rank(frame["momentum"])
            scores = {
                symbol: {
                    "quality": float(quality.loc[symbol]),
                    "growth": float(growth.loc[symbol]),
                    "momentum": float(momentum_rank.loc[symbol]),
                }
                for symbol in frame.index
            }
            for name, factor_weights in weights.items():
                composite = {
                    symbol: sum(factor_weights[group] * values[group]
                                for group in ("quality", "growth", "momentum"))
                    for symbol, values in scores.items()
                }
                targets[name][day] = sorted(
                    composite, key=lambda symbol: (-composite[symbol], symbol)
                )[:POSITIONS]

        coverage.append({
            "date": day.isoformat(),
            "point_in_time_members": len(membership.get(day, set())),
            "momentum_eligible": len(momentum),
            "financially_mapped_eligible": len(rows),
            "signals_created": {
                name: day in target_days for name, target_days in targets.items()
            },
        })

    if stage == "final":
        selected = read_protocol().get("selected_strategy")
        if not selected or selected not in weights:
            raise ValueError("最终留出前必须先冻结策略选择结果")
        targets = {selected: targets[selected]}
    return targets, {"monthly_coverage": coverage,
                     "signal_months": len(signal_days),
                     "created_months": {name: len(rows) for name, rows in targets.items()}}


def trim_to_weight_cap(nav: float, weights: dict, tradable: set[str],
                       fee_rate: float) -> tuple[float, dict, float]:
    sold = 0.0
    for _ in range(20):
        post_cost_nav = max(1e-12, 1.0 - fee_rate * sold)
        revised = sum(max(0.0, value - WEIGHT_CAP * post_cost_nav)
                      for symbol, value in weights.items() if symbol in tradable)
        if abs(revised - sold) < 1e-12:
            sold = revised
            break
        sold = revised
    post_cost_nav = max(1e-12, 1.0 - fee_rate * sold)
    adjusted = {
        symbol: (min(value, WEIGHT_CAP * post_cost_nav) if symbol in tradable else value)
        / post_cost_nav
        for symbol, value in weights.items()
        if value > 1e-15
    }
    return nav * post_cost_nav, adjusted, sold


def rebalance_to_targets(nav: float, weights: dict, target_names: list[str],
                         tradable: set[str], fee_rate: float) -> tuple[float, dict, float, set]:
    frozen = {symbol: value for symbol, value in weights.items() if symbol not in tradable}
    eligible_targets = sorted(set(target_names).intersection(tradable))
    post_cost_nav = 1.0
    new_dollars = {}
    turnover = 0.0
    for _ in range(30):
        remaining = max(0.0, post_cost_nav - sum(frozen.values()))
        per_name = min(WEIGHT_CAP * post_cost_nav,
                       remaining / len(eligible_targets) if eligible_targets else 0.0)
        new_dollars = dict(frozen)
        new_dollars.update({symbol: per_name for symbol in eligible_targets})
        traded_names = set(weights).union(eligible_targets).intersection(tradable)
        turnover = sum(abs(new_dollars.get(symbol, 0.0) - weights.get(symbol, 0.0))
                       for symbol in traded_names)
        revised = max(1e-12, 1.0 - fee_rate * turnover)
        if abs(revised - post_cost_nav) < 1e-12:
            post_cost_nav = revised
            break
        post_cost_nav = revised
    remaining = max(0.0, post_cost_nav - sum(frozen.values()))
    per_name = min(WEIGHT_CAP * post_cost_nav,
                   remaining / len(eligible_targets) if eligible_targets else 0.0)
    new_dollars = dict(frozen)
    new_dollars.update({symbol: per_name for symbol in eligible_targets})
    traded_names = set(weights).union(eligible_targets).intersection(tradable)
    turnover = sum(abs(new_dollars.get(symbol, 0.0) - weights.get(symbol, 0.0))
                   for symbol in traded_names)
    post_cost_nav = max(1e-12, 1.0 - fee_rate * turnover)
    normalized = {symbol: value / post_cost_nav for symbol, value in new_dollars.items() if value > 1e-15}
    pending_sells = set(normalized).difference(target_names)
    return nav * post_cost_nav, normalized, turnover, pending_sells


def simulate(calendar: list[date], panel: pd.DataFrame, targets: dict,
             fee_bps: int) -> tuple[pd.Series, dict]:
    observed = panel.to_numpy(dtype=np.float64, copy=False)
    carried = panel.ffill().to_numpy(dtype=np.float64, copy=False)
    symbols = list(panel.columns)
    symbol_index = {symbol: index for index, symbol in enumerate(symbols)}
    day_index = {day: index for index, day in enumerate(calendar)}
    execute_on = {
        day_index[signal_day] + 1: names
        for signal_day, names in targets.items()
        if signal_day in day_index and day_index[signal_day] + 1 < len(calendar)
    }
    fee_rate = fee_bps / 10_000.0
    nav = 1.0
    weights = {}
    pending_sells = set()
    nav_rows = []
    first_invested = None
    total_turnover = 0.0
    cap_turnover = 0.0
    forced_sales = 0
    cap_days = 0
    max_weight = 0.0
    max_tradable_weight = 0.0
    max_untradable_weight = 0.0
    tradable_cap_breach_days = 0
    untradable_cap_breach_days = 0

    for index, day in enumerate(calendar):
        if index:
            returns = {}
            for symbol, weight in list(weights.items()):
                column = symbol_index[symbol]
                previous, current = carried[index - 1, column], carried[index, column]
                returns[symbol] = (float(current / previous - 1.0)
                                   if np.isfinite(previous) and np.isfinite(current) and previous > 0
                                   else 0.0)
            portfolio_return = sum(weight * returns.get(symbol, 0.0)
                                   for symbol, weight in weights.items())
            gross = max(1e-12, 1.0 + portfolio_return)
            nav *= gross
            weights = {
                symbol: weight * (1.0 + returns.get(symbol, 0.0)) / gross
                for symbol, weight in weights.items()
                if returns.get(symbol, 0.0) > -1.0
            }

        tradable = {
            symbol for symbol, column in symbol_index.items()
            if np.isfinite(observed[index, column])
        }
        if pending_sells:
            sale_names = pending_sells.intersection(tradable)
            sale_turnover = sum(weights.get(symbol, 0.0) for symbol in sale_names)
            if sale_turnover > 0:
                post_cost = max(1e-12, 1.0 - fee_rate * sale_turnover)
                nav *= post_cost
                weights = {symbol: value / post_cost for symbol, value in weights.items()
                           if symbol not in sale_names}
                total_turnover += sale_turnover
                forced_sales += len(sale_names)
            pending_sells.difference_update(sale_names)

        if weights:
            nav, weights, sold = trim_to_weight_cap(nav, weights, tradable, fee_rate)
            if sold > 0:
                total_turnover += sold
                cap_turnover += sold
                cap_days += 1

        names = execute_on.get(index)
        if names is not None:
            nav, weights, turnover, pending_sells = rebalance_to_targets(
                nav, weights, names, tradable, fee_rate
            )
            total_turnover += turnover
            if weights and first_invested is None:
                first_invested = day

        tradable_weights = [value for symbol, value in weights.items() if symbol in tradable]
        untradable_weights = [value for symbol, value in weights.items() if symbol not in tradable]
        session_max = max(weights.values(), default=0.0)
        tradable_max = max(tradable_weights, default=0.0)
        untradable_max = max(untradable_weights, default=0.0)
        max_weight = max(max_weight, session_max)
        max_tradable_weight = max(max_tradable_weight, tradable_max)
        max_untradable_weight = max(max_untradable_weight, untradable_max)
        if tradable_max > WEIGHT_CAP + 1e-8:
            tradable_cap_breach_days += 1
        if untradable_max > WEIGHT_CAP + 1e-8:
            untradable_cap_breach_days += 1
        nav_rows.append((day, nav))

    return pd.Series({day: value for day, value in nav_rows}, dtype=float), {
        "first_invested_session": first_invested.isoformat() if first_invested else None,
        "max_observed_weight": max_weight,
        "max_tradable_weight": max_tradable_weight,
        "max_untradable_weight": max_untradable_weight,
        "daily_cap_enforcement_sessions": cap_days,
        "cap_sell_turnover_fraction": cap_turnover,
        "total_two_way_turnover_fraction": total_turnover,
        "deferred_exit_fills": forced_sales,
        "sessions_with_tradable_position_over_cap": tradable_cap_breach_days,
        "sessions_with_untradable_position_over_cap": untradable_cap_breach_days,
    }


def performance(nav: pd.Series, start: date, end: date,
                available_from: date | None = None) -> dict:
    begin = max(start, available_from) if available_from else start
    dates = sorted(day for day in nav.index if day <= end)
    first = next((index for index, day in enumerate(dates) if day >= begin), None)
    if first is None or first == 0:
        return {"start": None, "end": None, "cagr": None, "total_return": None,
                "max_drawdown": None, "sharpe": None}
    selected = dates[first - 1:]
    path = nav.reindex(selected).astype(float)
    if len(path) < 2 or path.iloc[0] <= 0:
        return {"start": None, "end": None, "cagr": None, "total_return": None,
                "max_drawdown": None, "sharpe": None}
    total = float(path.iloc[-1] / path.iloc[0] - 1.0)
    years = (path.index[-1] - path.index[0]).days / 365.25
    daily = path.pct_change().dropna()
    drawdown = path / path.cummax() - 1.0
    return {
        "start": path.index[1].isoformat(),
        "base_close": path.index[0].isoformat(),
        "end": path.index[-1].isoformat(),
        "total_return": total,
        "ending_balance_on_100k": float(100_000.0 * path.iloc[-1] / path.iloc[0]),
        "cagr": float((1.0 + total) ** (1.0 / years) - 1.0) if years > 0 and total > -1 else -1.0,
        "max_drawdown": float(drawdown.min()),
        "sharpe": float(daily.mean() / daily.std() * np.sqrt(252)) if daily.std() > 0 else None,
    }


def benchmark_nav(prices: dict) -> dict:
    return {name: (series / series.iloc[0]).astype(float) for name, series in prices.items()}


def aligned_performance(strategy: pd.Series, benchmark: pd.Series,
                        start: date, end: date,
                        available_from: date | None = None) -> dict:
    begin = max(start, available_from) if available_from else start
    common = sorted(set(strategy.index).intersection(benchmark.index))
    eligible = [day for day in common if day <= end]
    first = next((index for index, day in enumerate(eligible) if day >= begin), None)
    if first is None or first == 0:
        return {"strategy": {}, "benchmark": {}, "excess_cagr": None}
    days = eligible[first - 1:]
    left = performance(strategy.reindex(days), begin, end)
    right = performance(benchmark.reindex(days), begin, end)
    return {
        "strategy": left,
        "benchmark": right,
        "excess_cagr": (left["cagr"] - right["cagr"])
        if left.get("cagr") is not None and right.get("cagr") is not None else None,
    }


def development() -> None:
    protocol = read_protocol()
    calendar, panel, benchmark_prices, _no_trade, price_audit = load_prices(DEV_END)
    signal_days = month_end_sessions(calendar, DEV_END)
    memberships, membership_audit = load_memberships(signal_days)
    cik_map, map_audit = load_cik_map(signal_days)
    sec_metrics, sec_audit = load_sec_metrics(cik_map, signal_days)
    targets, coverage = make_targets(
        calendar, panel, signal_days, memberships, cik_map, sec_metrics, "development"
    )
    benchmarks = benchmark_nav(benchmark_prices)
    folds = [(date.fromisoformat(a), date.fromisoformat(b))
             for a, b in protocol["development_folds"]]
    strategies, audits = {}, {}
    for name, target_days in targets.items():
        strategies[name], audits[name] = {}, {}
        for fee in FEES_BPS:
            nav, simulation_audit = simulate(calendar, panel, target_days, fee)
            audits[name][f"{fee}bp"] = simulation_audit
            invested = date.fromisoformat(simulation_audit["first_invested_session"])
            strategies[name][f"{fee}bp"] = {
                "folds": {},
                "aligned_vs_SPY": {},
                "aligned_vs_QQQ": {},
            }
            for fold_index, (start, end) in enumerate(folds, start=1):
                key = f"fold_{fold_index}_{start.year}_{end.year}"
                strategies[name][f"{fee}bp"]["folds"][key] = performance(nav, start, end, invested)
                strategies[name][f"{fee}bp"]["aligned_vs_SPY"][key] = aligned_performance(
                    nav, benchmarks["SPY"], start, end, invested
                )
                strategies[name][f"{fee}bp"]["aligned_vs_QQQ"][key] = aligned_performance(
                    nav, benchmarks["QQQ"], start, end, invested
                )
    candidate_names = list(protocol["candidate_strategies"])
    selection = {}
    for name in candidate_names:
        excess = [row["excess_cagr"] for row in
                  strategies[name]["10bp"]["aligned_vs_QQQ"].values()
                  if row.get("excess_cagr") is not None]
        selection[name] = {
            "median_excess_cagr_vs_QQQ_10bp": float(np.median(excess)) if excess else None,
            "folds_above_QQQ": sum(value > 0 for value in excess),
            "total_two_way_turnover_fraction": audits[name]["10bp"]["total_two_way_turnover_fraction"],
        }
    result = {
        "version": "v43-pit-sp500-fundamental-momentum",
        "stage": "development_only",
        "research_status": "开发期；2021-2024最终留出未读取，不能据此宣称实盘有效",
        "data": {
            **price_audit,
            "point_in_time_membership": membership_audit,
            "cik_bridge": map_audit,
            "sec_companyfacts": sec_audit,
            "source_snapshot_sha256": {
                name: digest(DATA_DIR / name) for name in (
                    "prices.parquet", "membership_intervals.parquet", "no_trade_days.csv",
                    "exit_gaps.csv", "recycled_tickers.csv",
                )
            },
        },
        "selection_rule": protocol["development_selection_rule"],
        "coverage": coverage,
        "simulation_audit": audits,
        "strategies": strategies,
        "selection_metrics": selection,
        "no_lookahead_audits": {
            "sec_filing_date": "SEC helper filters filed < signal date and report end <= signal date",
            "price_execution": "month-end signal after close; next SPY session close execution",
            "universe": "constituent interval effective on the signal date; interval end is not used as a model feature",
            "forward_labels": "none; factor weights are frozen constants and no future return is used for training",
            "development_data_cap": DEV_END.isoformat(),
        },
        "limitations": [
            "外部S&P500档案由社区维护；本地自带CRSP交叉核验报告，但不是官方授权的历史证券主数据。",
            "财报因子仅覆盖可由本地日期-代码-CIK桥接并匹配SEC CompanyFacts的成分股；每月覆盖必须查看。",
            "停牌日不允许交易；复牌价格跳空计入持仓，停牌证券无法保证立即按目标权重成交。",
            "本策略比较不构成收益保证；留出期运行后不可回头调参。",
        ],
    }
    output = EXPERIMENT / "development_result.json"
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"result": str(output), "data": result["data"],
                      "coverage_months": coverage["created_months"],
                      "selection_metrics": selection}, ensure_ascii=False, indent=2))


def final_holdout() -> None:
    protocol = read_protocol()
    if not protocol.get("selection_frozen") or not protocol.get("selected_strategy"):
        raise ValueError("请先根据开发期规则冻结唯一策略")
    calendar, panel, benchmark_prices, _no_trade, price_audit = load_prices(FINAL_END)
    signal_days = month_end_sessions(calendar, FINAL_END)
    memberships, membership_audit = load_memberships(signal_days)
    cik_map, map_audit = load_cik_map(signal_days)
    sec_metrics, sec_audit = load_sec_metrics(cik_map, signal_days)
    targets, coverage = make_targets(
        calendar, panel, signal_days, memberships, cik_map, sec_metrics, "final"
    )
    selected_name = protocol["selected_strategy"]
    benchmark_series = benchmark_nav(benchmark_prices)
    strategy_results, audits, navs = {}, {}, {}
    invested_from = None
    for fee in FEES_BPS:
        nav, audit = simulate(calendar, panel, targets[selected_name], fee)
        navs[f"{fee}bp"] = nav
        audits[f"{fee}bp"] = audit
        invested_from = date.fromisoformat(audit["first_invested_session"])
        strategy_results[f"{fee}bp"] = {
            "strategy": performance(nav, FINAL_START, FINAL_END, invested_from),
            "aligned_vs_SPY": aligned_performance(
                nav, benchmark_series["SPY"], FINAL_START, FINAL_END, invested_from
            ),
            "aligned_vs_QQQ": aligned_performance(
                nav, benchmark_series["QQQ"], FINAL_START, FINAL_END, invested_from
            ),
        }
    benchmark_results = {
        name: performance(series, FINAL_START, FINAL_END)
        for name, series in benchmark_series.items()
    }
    result = {
        "version": "v43-pit-sp500-fundamental-momentum",
        "stage": "frozen_final_holdout_once",
        "status": "目标检查结果如实展示；未达标时不自动调参",
        "strategy": selected_name,
        "holdout": [FINAL_START.isoformat(), FINAL_END.isoformat()],
        "initial_balance_usd": 100000,
        "data": {
            **price_audit,
            "point_in_time_membership": membership_audit,
            "cik_bridge": map_audit,
            "sec_companyfacts": sec_audit,
            "source_snapshot_sha256": {
                name: digest(DATA_DIR / name) for name in (
                    "prices.parquet", "membership_intervals.parquet", "no_trade_days.csv",
                    "exit_gaps.csv", "recycled_tickers.csv",
                )
            },
        },
        "selection_frozen_from_development": {
            "rule": protocol["development_selection_rule"],
            "selected_strategy": selected_name,
            "freeze_record": protocol.get("freeze_record"),
        },
        "coverage": coverage,
        "simulation_audit": audits,
        "strategy_results": strategy_results,
        "benchmarks": benchmark_results,
        "no_lookahead_audits": {
            "sec_filing_date": "SEC helper filters filed < signal date and report end <= signal date",
            "price_execution": "month-end signal after close; next SPY session close execution",
            "universe": "constituent interval effective on the signal date; no future constituents used",
            "forward_labels": "none; selected factor weights were fixed before holdout",
            "data_hard_cap": FINAL_END.isoformat(),
            "protocol_sha256": digest(PROTOCOL_FILE),
            "script_sha256": digest(Path(__file__)),
        },
        "pass_criteria": {
            "net_cagr_strictly_above_50_percent_at_5bp": strategy_results["5bp"]["strategy"]["cagr"] > 0.50,
            "beats_spy_same_window_at_5bp": strategy_results["5bp"]["aligned_vs_SPY"]["excess_cagr"] > 0,
            "beats_qqq_same_window_at_5bp": strategy_results["5bp"]["aligned_vs_QQQ"]["excess_cagr"] > 0,
        },
        "limitations": [
            "该公开社区档案具有逐日点时成分和本地交叉核验资料，但仍需独立验证其价格、股息与身份映射。",
            "历史SEC财报通过日期-代码-CIK桥接；覆盖不足或代码身份歧义会减少候选范围。",
            "每边5/10基点是成本情景，不是嘉信账户实际成交回报；市场冲击可能更高。",
            "历史样本结果不代表未来收益或实盘表现。",
        ],
    }
    output = EXPERIMENT / "final_holdout_result.json"
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"result": str(output), "strategy": selected_name,
                      "holdout": result["holdout"], "strategy_results": strategy_results,
                      "benchmarks": benchmark_results, "pass_criteria": result["pass_criteria"],
                      "data": result["data"], "coverage_months": coverage["created_months"]},
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    stage = sys.argv[1] if len(sys.argv) > 1 else "development"
    if stage == "development":
        development()
    elif stage == "final":
        final_holdout()
    else:
        raise SystemExit("用法：run_backtest.py development|final")
