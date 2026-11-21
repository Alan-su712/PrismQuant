"""以旧版公开价格档案核验点时财务与动量的滚动组合。"""

from __future__ import annotations

import csv
import json
import sys
import zipfile
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.append(str(ROOT / ".runtime" / "audit-venv" / "Lib" / "site-packages"))
sys.path.insert(0, str(ROOT / "research"))

import duckdb
import numpy as np
import pandas as pd

import fundamental_momentum_backtest as fundamentals

PRICE_FILE = ROOT / ".runtime" / "nasdaq_wiki_prices.parquet"
FINSABER_GLOB = str(ROOT / ".runtime" / "finsaber_v2_price" / "*.parquet")
COMPANYFACTS = ROOT / "data_clean" / "pre2025" / "companyfacts.zip"
BENCHMARK_DIR = ROOT / ".runtime" / "v42_benchmarks"
OUTPUT = Path(__file__).with_name("result.json")

DATA_START = date(1996, 1, 1)
FIRST_SIGNAL = date(2000, 1, 1)
DATA_END = date(2018, 3, 27)
DEV_START = date(2001, 1, 1)
DEV_END = date(2010, 12, 31)
VALIDATION_START = date(2011, 1, 1)
POSITIONS = 50
WEIGHT_CAP = 0.0199
MIN_PRICE = 5.0
MIN_DOLLAR_VOLUME = 5_000_000.0
MIN_HISTORY = 240
MAX_GAP = 6
IC_WINDOW = 36
IC_MIN_MONTHS = 24
IC_MIN_SYMBOLS = 50
SHRINK_TO_EQUAL = 0.5
LABEL_HORIZON = 21
FEES_BPS = (5, 10)


def normalize_symbol(value: str) -> str:
    return value.strip().upper().replace(".", "-").replace("/", "-")


def load_prices() -> tuple[list[date], pd.DataFrame, pd.DataFrame, pd.DataFrame,
                            list[date], dict]:
    connection = duckdb.connect()
    raw = connection.execute(
        """
        SELECT upper(ticker) AS ticker, CAST(day AS DATE) AS day,
               close, adj_close, volume
        FROM read_parquet(?)
        WHERE day >= ? AND day <= ? AND close > 0 AND adj_close > 0
        """,
        [str(PRICE_FILE), DATA_START.isoformat(), DATA_END.isoformat()],
    ).df()
    connection.close()
    raw["day"] = pd.to_datetime(raw["day"])
    raw["dollar_volume"] = raw["close"] * raw["volume"]
    raw.sort_values(["ticker", "day"], inplace=True)
    raw["adv20"] = raw.groupby("ticker", sort=False)["dollar_volume"].transform(
        lambda values: values.rolling(20, min_periods=20).mean()
    )

    # WIKI 不含 SPY；用独立 SPY 日线的交易日期建立市场日历。
    spy_dates = pd.read_csv(BENCHMARK_DIR / "spy_yahoo_adjclose.csv", usecols=["date"])
    calendar = sorted(
        pd.to_datetime(spy_dates["date"])
        .loc[lambda values: values.between(pd.Timestamp(DATA_START), pd.Timestamp(DATA_END))]
        .dt.date.unique()
    )
    calendar_index = {day: index for index, day in enumerate(calendar)}
    signal_days = [
        day for index, day in enumerate(calendar)
        if index >= 252 and day >= FIRST_SIGNAL and index + 1 < len(calendar)
        and (index + 1 == len(calendar)
             or (calendar[index + 1].year, calendar[index + 1].month)
             != (day.year, day.month))
    ]
    signal_timestamps = pd.to_datetime(signal_days)
    price_panel = raw.pivot(index="day", columns="ticker", values="adj_close").reindex(
        pd.to_datetime(calendar)
    )
    signal_rows = raw.loc[raw["day"].isin(signal_timestamps)]
    close_at_signal = signal_rows.pivot(
        index="day", columns="ticker", values="close"
    ).reindex(signal_timestamps)
    adv_at_signal = signal_rows.pivot(
        index="day", columns="ticker", values="adv20"
    ).reindex(signal_timestamps)
    price_panel.index = calendar
    close_at_signal.index = signal_days
    adv_at_signal.index = signal_days

    audit = {
        "rows_used": int(len(raw)),
        "symbols": int(raw["ticker"].nunique()),
        "start": min(calendar).isoformat(),
        "end": max(calendar).isoformat(),
        "signal_months": len(signal_days),
        "calendar_source": "Yahoo Finance SPY observed trading dates, independent of the WIKI stock universe",
    }
    return calendar, price_panel, close_at_signal, adv_at_signal, signal_days, audit


def load_cik_map(signal_days: list[date]) -> tuple[dict, dict]:
    if not signal_days:
        return {}, {"matched_symbol_days": 0, "ambiguous_symbol_days": 0}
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
        return {}, {"matched_symbol_days": 0, "ambiguous_symbol_days": 0}
    frame["day"] = pd.to_datetime(frame["day"]).dt.date
    frame["symbol"] = frame["symbol"].map(normalize_symbol)
    counts = frame.groupby(["day", "symbol"])["cik"].nunique()
    ambiguous = {key for key, count in counts.items() if count != 1}
    mapping = {}
    for row in frame.itertuples(index=False):
        key = (row.day, row.symbol)
        if key not in ambiguous:
            mapping[key] = str(row.cik).zfill(10)
    return mapping, {
        "matched_symbol_days": len(mapping),
        "ambiguous_symbol_days": len(ambiguous),
    }


def load_sec_metrics(cik_map: dict, signal_days: list[date]) -> tuple[dict, dict]:
    if not COMPANYFACTS.exists():
        raise FileNotFoundError("缺少本地 SEC companyfacts 档案")
    ciks = sorted(set(cik_map.values()))
    metrics_by_day_cik = {}
    matched = 0
    with zipfile.ZipFile(COMPANYFACTS) as archive:
        names = {Path(name).stem.upper(): name for name in archive.namelist()}
        for cik in ciks:
            member = names.get(f"CIK{cik}")
            if member is None:
                continue
            try:
                series = fundamentals._company_series(json.loads(archive.read(member)))
            except (json.JSONDecodeError, UnicodeDecodeError, ValueError):
                continue
            matched += 1
            for day in signal_days:
                metrics = fundamentals._company_metrics(series, day)
                if metrics:
                    metrics_by_day_cik[(day, cik)] = metrics
    return metrics_by_day_cik, {"mapped_ciks": len(ciks), "sec_files_found": matched}


def percentile(values: pd.Series) -> pd.Series:
    return values.rank(method="average", pct=True)


def make_feature_panels(calendar: list[date], price_panel: pd.DataFrame,
                        close_at_signal: pd.DataFrame, adv_at_signal: pd.DataFrame,
                        signal_days: list[date], cik_map: dict,
                        sec_metrics: dict) -> tuple[dict, dict, dict]:
    prices = price_panel.to_numpy(dtype=np.float64, copy=False)
    symbols = list(price_panel.columns)
    symbol_index = {symbol: index for index, symbol in enumerate(symbols)}
    day_index = {day: index for index, day in enumerate(calendar)}
    feature_panels, targets = {}, {
        "momentum_all": {},
        "momentum_financial_universe": {},
        "equal_growth_quality_momentum": {},
    }
    coverage = {name: 0 for name in targets}
    coverage["dynamic_growth_quality_momentum"] = 0

    for day in signal_days:
        index = day_index[day]
        closes = close_at_signal.loc[day]
        adv = adv_at_signal.loc[day]
        momentum = {}
        for symbol in symbols:
            column = symbol_index[symbol]
            history = prices[index - 252:index + 1, column]
            if len(history) < 253 or np.isfinite(history).sum() < MIN_HISTORY:
                continue
            observed = np.flatnonzero(np.isfinite(history))
            if len(observed) < 2 or np.diff(observed).max() > MAX_GAP:
                continue
            old, recent = history[0], history[-22]
            price = closes.get(symbol, np.nan)
            dollar_volume = adv.get(symbol, np.nan)
            if (not np.isfinite(old) or not np.isfinite(recent) or old <= 0
                    or not np.isfinite(price) or price < MIN_PRICE
                    or not np.isfinite(dollar_volume) or dollar_volume < MIN_DOLLAR_VOLUME):
                continue
            momentum[symbol] = float(recent / old - 1.0)
        if len(momentum) < POSITIONS:
            continue
        momentum_rank = percentile(pd.Series(momentum, dtype=float))
        targets["momentum_all"][day] = momentum_rank.sort_values(
            ascending=False, kind="mergesort"
        ).head(POSITIONS).index.tolist()
        coverage["momentum_all"] += 1

        rows = []
        for symbol, value in momentum.items():
            cik = cik_map.get((day, symbol))
            if not cik:
                continue
            metrics = sec_metrics.get((day, cik))
            if not metrics or metrics.get("revenue_growth") is None:
                continue
            quality = {name: metrics.get(name) for name in
                       ("operating_margin", "fcf_margin", "roa")}
            growth = {name: metrics.get(name) for name in
                      ("revenue_growth", "net_income_growth", "revenue_growth_acceleration")}
            if not any(value is not None for value in quality.values()):
                continue
            rows.append({"symbol": symbol, "momentum": value, **quality, **growth})
        if len(rows) < POSITIONS:
            continue
        frame = pd.DataFrame(rows).set_index("symbol").sort_index()
        feature_ranks = frame.rank(method="average", pct=True)
        quality_score = feature_ranks[["operating_margin", "fcf_margin", "roa"]].mean(
            axis=1, skipna=True
        )
        growth_score = feature_ranks[
            ["revenue_growth", "net_income_growth", "revenue_growth_acceleration"]
        ].mean(axis=1, skipna=True)
        momentum_score = percentile(frame["momentum"])
        feature_panels[day] = {
            symbol: {
                "quality": float(quality_score.loc[symbol]),
                "growth": float(growth_score.loc[symbol]),
                "momentum": float(momentum_score.loc[symbol]),
            }
            for symbol in frame.index
        }
        targets["momentum_financial_universe"][day] = momentum_score.sort_values(
            ascending=False, kind="mergesort"
        ).head(POSITIONS).index.tolist()
        equal_score = (quality_score + growth_score + momentum_score) / 3.0
        targets["equal_growth_quality_momentum"][day] = equal_score.sort_values(
            ascending=False, kind="mergesort"
        ).head(POSITIONS).index.tolist()
        coverage["momentum_financial_universe"] += 1
        coverage["equal_growth_quality_momentum"] += 1
    return feature_panels, targets, coverage


def build_forward_labels(calendar: list[date], price_panel: pd.DataFrame,
                         feature_panels: dict) -> tuple[dict, dict]:
    prices = price_panel.to_numpy(dtype=np.float64, copy=False)
    symbols = list(price_panel.columns)
    symbol_index = {symbol: index for index, symbol in enumerate(symbols)}
    day_index = {day: index for index, day in enumerate(calendar)}
    labels, label_end = {}, {}
    for day, panel in feature_panels.items():
        index = day_index[day]
        end_index = index + LABEL_HORIZON + 1
        if end_index >= len(calendar):
            continue
        outcomes = {}
        for symbol in panel:
            column = symbol_index[symbol]
            path = prices[index + 1:end_index + 1, column]
            if (len(path) != LABEL_HORIZON + 1 or not np.isfinite(path[0])
                    or not np.isfinite(path[-1]) or path[0] <= 0
                    or np.isfinite(path).sum() < LABEL_HORIZON - 1):
                continue
            observed = np.flatnonzero(np.isfinite(path))
            if len(observed) < 2 or np.diff(observed).max() > MAX_GAP:
                continue
            outcomes[symbol] = float(path[-1] / path[0] - 1.0)
        if len(outcomes) >= IC_MIN_SYMBOLS:
            labels[day] = percentile(pd.Series(outcomes, dtype=float)).to_dict()
            label_end[day] = calendar[end_index]
    return labels, label_end


def build_ic_history(feature_panels: dict, labels: dict) -> dict:
    history = {}
    for day, panel in feature_panels.items():
        target = labels.get(day)
        if not target:
            continue
        common = sorted(set(panel).intersection(target))
        if len(common) < IC_MIN_SYMBOLS:
            continue
        forward = np.asarray([target[symbol] for symbol in common], dtype=np.float64)
        if np.std(forward) == 0:
            continue
        values = {}
        for group in ("quality", "growth", "momentum"):
            factor = np.asarray([panel[symbol][group] for symbol in common], dtype=np.float64)
            if np.std(factor) == 0:
                continue
            ic = float(np.corrcoef(factor, forward)[0, 1])
            if np.isfinite(ic):
                values[group] = ic
        if values:
            history[day] = values
    return history


def dynamic_weights(day: date, current_index: int, calendar: list[date],
                    ic_history: dict, label_end: dict) -> tuple[dict, dict]:
    day_index = {value: index for index, value in enumerate(calendar)}
    matured = [
        prior for prior in sorted(ic_history)
        if prior < day and label_end.get(prior) is not None
        and day_index[label_end[prior]] <= current_index
    ]
    result, counts, latest = {}, {}, None
    for group in ("quality", "growth", "momentum"):
        series = [(prior, ic_history[prior][group]) for prior in matured
                  if group in ic_history[prior]][-IC_WINDOW:]
        counts[group] = len(series)
        result[group] = float(np.mean([value for _, value in series])) if series else 0.0
        if series and (latest is None or series[-1][0] > latest):
            latest = series[-1][0]
    if any(counts[group] < IC_MIN_MONTHS for group in counts):
        weights = {group: 1.0 / 3.0 for group in counts}
    else:
        positive = {group: max(0.0, result[group]) for group in counts}
        total = sum(positive.values())
        learned = ({group: 1.0 / 3.0 for group in counts} if total == 0 else
                   {group: positive[group] / total for group in counts})
        weights = {
            group: (1.0 - SHRINK_TO_EQUAL) / 3.0 + SHRINK_TO_EQUAL * learned[group]
            for group in counts
        }
    audit = {
        "ic_mean": result,
        "matured_months": counts,
        "latest_training_signal": latest.isoformat() if latest else None,
        "latest_training_label_end": label_end[latest].isoformat() if latest else None,
    }
    if audit["latest_training_label_end"] and label_end[latest] > day:
        raise AssertionError("动态因子权重读取了当时尚未完成的未来收益标签")
    return weights, audit


def add_dynamic_targets(calendar: list[date], signal_days: list[date],
                        feature_panels: dict, labels: dict, label_end: dict,
                        targets: dict, coverage: dict) -> tuple[dict, list]:
    ic_history = build_ic_history(feature_panels, labels)
    day_index = {day: index for index, day in enumerate(calendar)}
    weight_history = []
    targets["walkforward_dynamic_growth_quality_momentum"] = {}
    for day in signal_days:
        panel = feature_panels.get(day)
        if not panel:
            continue
        weights, audit = dynamic_weights(day, day_index[day], calendar, ic_history, label_end)
        scores = {
            symbol: sum(weights[group] * values[group]
                        for group in ("quality", "growth", "momentum"))
            for symbol, values in panel.items()
        }
        targets["walkforward_dynamic_growth_quality_momentum"][day] = sorted(
            scores, key=lambda symbol: (-scores[symbol], symbol)
        )[:POSITIONS]
        weight_history.append({"date": day.isoformat(), "weights": weights, **audit})
    coverage["walkforward_dynamic_growth_quality_momentum"] = len(
        targets["walkforward_dynamic_growth_quality_momentum"]
    )
    return targets, weight_history


def simulate(calendar: list[date], price_panel: pd.DataFrame, targets: dict,
             fee_bps: int) -> tuple[pd.Series, dict]:
    observed = price_panel.to_numpy(dtype=np.float64, copy=False)
    carried = price_panel.ffill(limit=5).to_numpy(dtype=np.float64, copy=False)
    symbols = list(price_panel.columns)
    symbol_index = {symbol: index for index, symbol in enumerate(symbols)}
    day_index = {day: index for index, day in enumerate(calendar)}
    execute_on = {
        day_index[signal_day] + 1: names
        for signal_day, names in targets.items()
        if signal_day in day_index and day_index[signal_day] + 1 < len(calendar)
    }
    weights, stale_days = {}, {}
    nav, output = 1.0, []
    max_close_weight = 0.0
    cap_turnover = 0.0
    cap_trades = 0
    forced_zero_exits = 0
    first_invested_session = None
    fee_rate = fee_bps / 10_000.0

    for index, day in enumerate(calendar):
        asset_returns = {}
        if index:
            for symbol in list(weights):
                column = symbol_index[symbol]
                if not np.isfinite(observed[index, column]):
                    stale_days[symbol] = stale_days.get(symbol, 0) + 1
                    if stale_days[symbol] > 5:
                        asset_returns[symbol] = -1.0
                        stale_days.pop(symbol, None)
                        forced_zero_exits += 1
                    else:
                        asset_returns[symbol] = 0.0
                    continue
                stale_days.pop(symbol, None)
                previous, current = carried[index - 1, column], carried[index, column]
                asset_returns[symbol] = (
                    float(current / previous - 1.0)
                    if np.isfinite(previous) and np.isfinite(current) and previous > 0 else 0.0
                )
            portfolio_return = sum(weight * asset_returns.get(symbol, 0.0)
                                   for symbol, weight in weights.items())
            gross = max(1e-12, 1.0 + portfolio_return)
            nav *= max(0.0, gross)
            weights = {
                symbol: weight * (1.0 + asset_returns.get(symbol, 0.0)) / gross
                for symbol, weight in weights.items()
                if asset_returns.get(symbol, 0.0) > -1.0
            }
            sold = 0.0
            for _ in range(5):
                post_cost_nav = 1.0 - fee_rate * sold
                revised = sum(max(0.0, value - WEIGHT_CAP * post_cost_nav)
                              for value in weights.values())
                if abs(revised - sold) < 1e-12:
                    break
                sold = revised
            if sold > 0:
                post_cost_nav = 1.0 - fee_rate * sold
                nav *= post_cost_nav
                weights = {
                    symbol: min(value, WEIGHT_CAP * post_cost_nav) / post_cost_nav
                    for symbol, value in weights.items()
                }
                cap_turnover += sold
                cap_trades += 1
            max_close_weight = max(max_close_weight, max(weights.values(), default=0.0))

        names = execute_on.get(index)
        if names is not None:
            new_weights = {
                symbol: WEIGHT_CAP for symbol in names
                if symbol in symbol_index and np.isfinite(observed[index, symbol_index[symbol]])
            }
            if new_weights and first_invested_session is None:
                first_invested_session = day
            traded = sum(abs(new_weights.get(symbol, 0.0) - weights.get(symbol, 0.0))
                         for symbol in set(weights) | set(new_weights))
            nav *= max(0.0, 1.0 - traded * fee_rate)
            weights = new_weights
            max_close_weight = max(max_close_weight, max(weights.values(), default=0.0))
        output.append((day, nav))
    return pd.Series({day: value for day, value in output}, dtype=float), {
        "max_observed_close_weight": max_close_weight,
        "cap_enforcement_days": cap_trades,
        "cap_sold_notional_fraction": cap_turnover,
        "forced_zero_exits_after_six_missing_sessions": forced_zero_exits,
        "first_invested_session": first_invested_session.isoformat() if first_invested_session else None,
    }


def performance(values: pd.Series, start: date, end: date,
                available_from: date | None = None) -> dict:
    effective_start = max(start, available_from) if available_from else start
    dates = sorted(day for day in values.index if day <= end)
    first = next((index for index, day in enumerate(dates) if day >= effective_start), None)
    if first is None or first == 0:
        return {"cagr": None, "total_return": None, "max_drawdown": None, "sharpe": None}
    selected_dates = dates[first - 1:]
    if not selected_dates or selected_dates[-1] < end:
        selected_dates = [day for day in selected_dates if day <= end]
    path = values.reindex(selected_dates).astype(float)
    if len(path) < 2 or path.iloc[0] <= 0:
        return {"cagr": None, "total_return": None, "max_drawdown": None, "sharpe": None}
    total = float(path.iloc[-1] / path.iloc[0] - 1.0)
    years = (path.index[-1] - effective_start).days / 365.25
    daily = path.pct_change().dropna()
    drawdown = path / path.cummax() - 1.0
    return {
        "start": effective_start.isoformat(),
        "requested_start": start.isoformat(),
        "end": path.index[-1].isoformat(),
        "total_return": total,
        "ending_balance_on_100k": float(100_000.0 * path.iloc[-1] / path.iloc[0]),
        "cagr": float((1.0 + total) ** (1.0 / years) - 1.0) if years > 0 and total > -1 else -1.0,
        "max_drawdown": float(drawdown.min()),
        "sharpe": float(daily.mean() / daily.std() * np.sqrt(252)) if daily.std() > 0 else None,
    }


def load_benchmarks() -> tuple[dict, dict]:
    sources = {
        "SPY": (BENCHMARK_DIR / "spy_yahoo_adjclose.csv", "adj_close", "Yahoo Finance SPY dividend-adjusted close"),
        "QQQ": (BENCHMARK_DIR / "qqq_yahoo_adjclose.csv", "adj_close", "Yahoo Finance QQQ dividend-adjusted close"),
        "NASDAQ100_TOTAL_RETURN": (BENCHMARK_DIR / "nasdaqxndx_fred.csv", "total_return_index", "FRED series NASDAQXNDX, source Nasdaq, Inc."),
    }
    navs, audit = {}, {}
    for name, (path, value_column, source) in sources.items():
        if not path.exists():
            raise FileNotFoundError(f"缺少基准数据快照：{path}")
        frame = pd.read_csv(path, usecols=["date", value_column])
        frame["date"] = pd.to_datetime(frame["date"]).dt.date
        frame[value_column] = pd.to_numeric(frame[value_column], errors="coerce")
        frame = frame.dropna().drop_duplicates("date").sort_values("date")
        prices = frame.set_index("date")[value_column].astype(float)
        prices = prices.loc[(prices.index >= DATA_START) & (prices.index <= DATA_END)]
        if len(prices) < 2 or (prices <= 0).any():
            raise ValueError(f"基准数据无效：{name}")
        navs[name] = prices / prices.iloc[0]
        audit[name] = {
            "source": source,
            "rows": int(len(prices)),
            "start": prices.index[0].isoformat(),
            "end": prices.index[-1].isoformat(),
        }
    return navs, audit


def aligned_performance(strategy: pd.Series, benchmark: pd.Series,
                        start: date, end: date,
                        strategy_available_from: date | None = None) -> dict:
    effective_start = max(start, strategy_available_from) if strategy_available_from else start
    common = sorted(set(strategy.index).intersection(benchmark.index))
    if not common:
        return {"strategy": None, "benchmark": None}
    strategy_path = strategy.reindex(common)
    benchmark_path = benchmark.reindex(common)
    return {
        "strategy": performance(strategy_path, effective_start, end),
        "benchmark": performance(benchmark_path, effective_start, end),
    }


def main() -> None:
    calendar, price_panel, close_at_signal, adv_at_signal, signal_days, data_audit = load_prices()
    cik_map, map_audit = load_cik_map(signal_days)
    sec_metrics, sec_audit = load_sec_metrics(cik_map, signal_days)
    feature_panels, targets, signal_coverage = make_feature_panels(
        calendar, price_panel, close_at_signal, adv_at_signal,
        signal_days, cik_map, sec_metrics,
    )
    labels, label_end = build_forward_labels(calendar, price_panel, feature_panels)
    targets, weight_history = add_dynamic_targets(
        calendar, signal_days, feature_panels, labels, label_end, targets, signal_coverage,
    )

    strategies, audit, strategy_navs = {}, {}, {}
    for name, target_days in targets.items():
        strategies[name], audit[name], strategy_navs[name] = {}, {}, {}
        for fee in FEES_BPS:
            nav, simulation_audit = simulate(calendar, price_panel, target_days, fee)
            strategy_navs[name][f"{fee}bp"] = nav
            audit[name][f"{fee}bp"] = simulation_audit
            invested_from = date.fromisoformat(simulation_audit["first_invested_session"])
            strategies[name][f"{fee}bp"] = {
                "development_2001_2010": performance(nav, DEV_START, DEV_END, invested_from),
                "validation_2011_2018_partial": performance(nav, VALIDATION_START, DATA_END, invested_from),
            }

    benchmark_navs, benchmark_audit = load_benchmarks()
    benchmarks = {
        name: {
            "development_2001_2010": performance(nav, DEV_START, DEV_END),
            "validation_2011_2018_partial": performance(nav, VALIDATION_START, DATA_END),
        }
        for name, nav in benchmark_navs.items()
    }
    aligned = {}
    for name, fee_navs in strategy_navs.items():
        aligned[name] = {}
        for period, start, end in (
            ("development_2001_2010", DEV_START, DEV_END),
            ("validation_2011_2018_partial", VALIDATION_START, DATA_END),
        ):
            aligned[name][period] = {
                benchmark: aligned_performance(
                    fee_navs["5bp"], benchmark_nav, start, end,
                    date.fromisoformat(audit[name]["5bp"]["first_invested_session"]),
                )
                for benchmark, benchmark_nav in benchmark_navs.items()
            }
    result = {
        "version": "v42-wiki-point-in-time-dynamic-factor-ic",
        "research_status": "探索性研究；不能作为实盘验收或收益保证",
        "data": {
            "source": "Nasdaq Data Link WIKI/PRICES archived table; local archived CSV converted to Parquet",
            **data_audit,
            "raw_archive": "Nasdaq Data Link WIKI/PRICES; 2018-03-27为末次价格日期",
            "invalid_rows_excluded_before_parquet": 1,
            "unique_ticker_day_duplicates": 0,
            "cik_map": map_audit,
            "sec_fundamentals": sec_audit,
            "finsaber_symbol_overlap_for_cik_bridge": 742,
            "finsaber_symbols_with_cik": 1018,
            "wiki_symbols_total": 3199,
            "return_basis": "Nasdaq WIKI adj_close; includes its historical split and dividend adjustments",
            "data_end": DATA_END.isoformat(),
            "benchmarks": benchmark_audit,
        },
        "method": {
            "universe": "signal-date price history plus trailing 20-session average dollar volume >= $5m and close >= $5; SEC-factor models also require same-date CIK and filed-date fundamentals",
            "financial_features": "growth: revenue growth, net income growth, revenue growth acceleration; quality: operating margin, FCF margin, ROA",
            "momentum": "adj_close at signal date minus 21 sessions divided by adj_close 252 sessions earlier, minus 1",
            "rebalance": "month-end signal after close; target weights applied at next observed SPY session close",
            "forward_label": "next-session close to the 22nd session close after signal, a 21-session forward total return",
            "weight_learning": "each group uses its last 36 matured monthly cross-sectional rank correlations; minimum 24 observations per group; learned weights shrink 50% toward equal thirds; otherwise equal thirds",
            "no_lookahead_audits": {
                "sec_filing_date": "SEC helper accepts filed < signal_date; same-day filings are excluded",
                "price_execution": "signals use month-end data and execute at the next market close",
                "dynamic_labels": "training labels are admitted only when label end date is on or before the current signal date",
                "future_holdout": "data after 2018-03-27 is absent from this run",
            },
            "portfolio": {
                "initial_balance_usd": 100000,
                "positions": POSITIONS,
                "per_stock_close_weight_cap": WEIGHT_CAP,
                "long_only": True,
                "leverage": False,
                "rebalance_cost_each_way_bps": list(FEES_BPS),
                "stale_quote_policy": "after six missing market sessions, position is valued at zero",
            },
            "windows": {
                "development": [DEV_START.isoformat(), DEV_END.isoformat()],
                "historical_validation": [VALIDATION_START.isoformat(), DATA_END.isoformat()],
            },
        },
        "signal_coverage": signal_coverage,
        "dynamic_factor_weight_history": weight_history,
        "simulation_audit": audit,
        "strategies": strategies,
        "benchmarks": benchmarks,
        "aligned_benchmark_comparisons": aligned,
        "limitations": [
            "Nasdaq页面说明该社区整理数据于2018-04停止维护，并不建议用于投资分析；本轮只用于独立历史诊断。",
            "历史价格档案没有可核实的退市现金回收记录；持仓缺价六个交易日按全损处理。",
            "点时财报仅对本地CIK交叉表覆盖的证券有效；交叉表覆盖少于完整WIKI股票池。",
            "旧票代码复用与公司更名仍可能混淆证券身份，不能视为完整无幸存者偏差数据。",
            "研究模型与历史验证期已用于探索；最终确认必须依靠冻结版本后的新前瞻模拟。",
        ],
    }
    OUTPUT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    summary = {
        "result": str(OUTPUT),
        "data": result["data"],
        "signal_coverage": signal_coverage,
        "development_2001_2010": {
            name: value["5bp"]["development_2001_2010"]
            for name, value in strategies.items()
        },
        "validation_2011_2018_partial": {
            name: value["5bp"]["validation_2011_2018_partial"]
            for name, value in strategies.items()
        },
        "benchmarks": benchmarks,
        "dynamic_weight_audit_tail": weight_history[-3:],
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
