"""用点时成分股、SEC 披露日期与动量因子做首轮滚动验证。"""

from __future__ import annotations

import csv
import json
import sys
import zipfile
from bisect import bisect_right
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.append(str(ROOT / ".runtime" / "audit-venv" / "Lib" / "site-packages"))
sys.path.insert(0, str(ROOT / "research"))
import duckdb
import numpy as np
import pandas as pd

import fundamental_momentum_backtest as fundamentals

PRICE_GLOB = str(ROOT / ".runtime" / "finsaber_v2_price" / "*.parquet")
PIT_FILE = ROOT / ".runtime" / "pit_universe" / "sp500_components_history.csv"
COMPANYFACTS = ROOT / "data_clean" / "pre2025" / "companyfacts.zip"
SCHWAB_DIR = ROOT / "data_clean" / "pre2025" / "schwab_all_stocks" / "daily"
OUTPUT = Path(__file__).with_name("result.json")
POSITIONS = 50
WEIGHT_CAP = 0.0199
TARGET_WEIGHT = 0.0195
FEES_BPS = (5, 10)
DEV_END = date(2020, 12, 31)


def read_memberships() -> tuple[list[date], list[set[str]]]:
    days, members = [], []
    with PIT_FILE.open("r", newline="", encoding="utf-8-sig") as handle:
        for row in csv.DictReader(handle):
            days.append(date.fromisoformat(row["date"]))
            members.append({value.strip().upper().replace(".", "-").replace("/", "-")
                            for value in row["tickers"].split(",") if value.strip()})
    return days, members


def build_price_panel() -> tuple[list[date], pd.DataFrame, dict[tuple[date, str], str], int]:
    connection = duckdb.connect()
    raw = connection.execute(
        """
        SELECT CAST(date AS DATE) AS day, upper(symbol) AS symbol,
               lpad(regexp_replace(CAST(cik AS VARCHAR), '\\.0$', ''), 10, '0') AS cik,
               close
        FROM read_parquet(?)
        WHERE close > 0 AND close IS NOT NULL
        """,
        [PRICE_GLOB],
    ).df()
    invalid = int(connection.execute(
        "SELECT count(*) FROM read_parquet(?) WHERE close IS NULL OR close <= 0",
        [PRICE_GLOB],
    ).fetchone()[0])
    connection.close()
    raw["day"] = pd.to_datetime(raw["day"])
    raw["symbol"] = raw["symbol"].str.replace(".", "-", regex=False).str.replace("/", "-", regex=False)
    days = sorted(raw["day"].drop_duplicates().dt.date.tolist())
    panel = raw.pivot_table(index="day", columns="symbol", values="close", aggfunc="last").reindex(pd.to_datetime(days))
    # 成分与证券身份都按当月最后一个有行情的日期读取。
    month_ends = set()
    for index, day in enumerate(days):
        if index + 1 == len(days) or (days[index + 1].year, days[index + 1].month) != (day.year, day.month):
            month_ends.add(day)
    cik_at_day = {
        (row.day.date(), row.symbol): row.cik
        for row in raw.loc[raw["day"].dt.date.isin(month_ends)].itertuples(index=False)
    }
    del raw
    return days, panel, cik_at_day, invalid


def build_fundamentals(ciks: set[str], signal_days: list[date]) -> dict[tuple[date, str], dict]:
    with zipfile.ZipFile(COMPANYFACTS) as archive:
        names = {Path(name).stem.upper(): name for name in archive.namelist()}
        output = {}
        for cik in sorted(ciks):
            member = names.get(f"CIK{cik}")
            if member is None:
                continue
            try:
                series = fundamentals._company_series(json.loads(archive.read(member)))
            except (json.JSONDecodeError, UnicodeDecodeError, ValueError):
                continue
            for day in signal_days:
                metrics = fundamentals._company_metrics(series, day)
                if metrics:
                    output[(day, cik)] = metrics
    return output


def percentile(values: pd.Series) -> pd.Series:
    return values.rank(method="average", pct=True)


def build_targets(days: list[date], panel: pd.DataFrame, cik_at_day: dict,
                  sec_metrics: dict, membership_days: list[date], membership_rows: list[set[str]]) -> tuple[dict, dict]:
    targets = {"momentum": {}, "quality_momentum": {}, "growth_momentum": {},
               "quality_gate_momentum": {}}
    signal_days = []
    day_index = {day: index for index, day in enumerate(days)}
    for index, day in enumerate(days):
        if index < 252 or index + 1 >= len(days):
            continue
        if (index + 1 == len(days) or (days[index + 1].year, days[index + 1].month) != (day.year, day.month)):
            signal_days.append(day)

    numeric = panel.to_numpy(dtype=np.float64, copy=False)
    symbols = list(panel.columns)
    symbol_index = {symbol: i for i, symbol in enumerate(symbols)}
    for day in signal_days:
        index = day_index[day]
        snapshot_index = bisect_right(membership_days, day) - 1
        if snapshot_index < 0 or (day - membership_days[snapshot_index]).days > 120:
            continue
        allowed = membership_rows[snapshot_index]
        momentum = {}
        for symbol in sorted(allowed):
            column = symbol_index.get(symbol)
            if column is None:
                continue
            history = numeric[index - 252:index + 1, column]
            if np.isfinite(history).sum() < 240 or not np.isfinite(history[-1]):
                continue
            observed = np.flatnonzero(np.isfinite(history))
            if len(observed) > 1 and np.diff(observed).max() > 6:
                continue
            old, recent = history[0], history[-22]
            if not np.isfinite(old) or not np.isfinite(recent) or old <= 0:
                continue
            momentum[symbol] = recent / old - 1.0
        if len(momentum) < POSITIONS:
            continue
        moment_rank = percentile(pd.Series(momentum, dtype=float))
        targets["momentum"][day] = moment_rank.sort_values(
            ascending=False, kind="mergesort"
        ).head(POSITIONS).index.tolist()

        rows = []
        for symbol, score in momentum.items():
            cik = cik_at_day.get((day, symbol))
            metrics = sec_metrics.get((day, cik)) if cik else None
            if not metrics:
                continue
            values = {key: metrics.get(key) for key in
                      ("revenue_growth", "operating_margin", "fcf_margin", "roa",
                       "net_income_growth", "revenue_growth_acceleration")}
            if values["revenue_growth"] is None or sum(
                values[key] is not None for key in
                ("revenue_growth", "operating_margin", "fcf_margin", "roa")
            ) < 2:
                continue
            rows.append({"symbol": symbol, "momentum": score, **values})
        if len(rows) < POSITIONS:
            continue
        frame = pd.DataFrame(rows).set_index("symbol")
        factor_ranks = frame[["revenue_growth", "operating_margin", "fcf_margin", "roa"]].rank(
            method="average", pct=True
        )
        quality_score = factor_ranks.mean(axis=1, skipna=True)
        hybrid = 0.5 * percentile(frame["momentum"]) + 0.5 * quality_score
        targets["quality_momentum"][day] = hybrid.sort_values(
            ascending=False, kind="mergesort"
        ).head(POSITIONS).index.tolist()
        quality_gate = quality_score.rank(method="average", pct=True) >= 0.5
        gated_momentum = percentile(frame.loc[quality_gate, "momentum"])
        if len(gated_momentum) >= POSITIONS:
            targets["quality_gate_momentum"][day] = gated_momentum.sort_values(
                ascending=False, kind="mergesort"
            ).head(POSITIONS).index.tolist()
        growth_factors = frame[["revenue_growth", "net_income_growth", "revenue_growth_acceleration"]]
        growth_score = growth_factors.rank(method="average", pct=True).mean(axis=1, skipna=True)
        growth_eligible = growth_factors.notna().sum(axis=1) >= 2
        growth_hybrid = (0.5 * percentile(frame.loc[growth_eligible, "momentum"])
                         + 0.5 * growth_score[growth_eligible])
        if len(growth_hybrid) >= POSITIONS:
            targets["growth_momentum"][day] = growth_hybrid.sort_values(
                ascending=False, kind="mergesort"
            ).head(POSITIONS).index.tolist()
    return targets, {"signal_months": len(signal_days),
                     "momentum_months": len(targets["momentum"]),
                     "quality_momentum_months": len(targets["quality_momentum"]),
                     "growth_momentum_months": len(targets["growth_momentum"]),
                     "quality_gate_momentum_months": len(targets["quality_gate_momentum"])}


def simulate(days: list[date], panel: pd.DataFrame, targets: dict, fee_bps: int) -> tuple[pd.Series, dict]:
    observed_close = panel.to_numpy(dtype=np.float64, copy=False)
    close = panel.ffill(limit=5).to_numpy(dtype=np.float64, copy=False)
    symbols = list(panel.columns)
    symbol_index = {symbol: i for i, symbol in enumerate(symbols)}
    month_end_targets = targets
    execute_on = {}
    day_pos = {day: index for index, day in enumerate(days)}
    for signal_day, names in month_end_targets.items():
        index = day_pos[signal_day]
        execute_on[index + 1] = names
    weights, missing_days, nav, returns = {}, {}, 1.0, []
    missing_position_days = 0
    forced_zero_exits = 0
    cap_sold_notional = 0.0
    cap_enforcement_trades = 0
    max_observed_close_weight = 0.0
    for index, day in enumerate(days):
        asset_returns = {}
        if index:
            for symbol, weight in list(weights.items()):
                column = symbol_index[symbol]
                previous, current = close[index - 1, column], close[index, column]
                if not np.isfinite(observed_close[index, column]):
                    missing_position_days += 1
                    missing_days[symbol] = missing_days.get(symbol, 0) + 1
                    if missing_days[symbol] > 5:
                        asset_returns[symbol] = -1.0
                        missing_days.pop(symbol, None)
                        forced_zero_exits += 1
                    else:
                        asset_returns[symbol] = 0.0
                    continue
                missing_days.pop(symbol, None)
                if np.isfinite(previous) and np.isfinite(current) and previous > 0:
                    asset_returns[symbol] = current / previous - 1.0
                else:
                    asset_returns[symbol] = 0.0
            daily_return = sum(weight * asset_returns.get(symbol, 0.0)
                               for symbol, weight in weights.items())
            nav *= max(0.0, 1.0 + daily_return)
            gross = max(1e-12, 1.0 + daily_return)
            weights = {
                symbol: weight * (1.0 + asset_returns.get(symbol, 0.0)) / gross
                for symbol, weight in weights.items()
                if asset_returns.get(symbol, 0.0) > -1.0
            }
            fee_rate = fee_bps / 10000.0
            sold = 0.0
            for _ in range(5):
                post_cost_nav = 1.0 - fee_rate * sold
                revised = sum(max(0.0, weight - WEIGHT_CAP * post_cost_nav)
                              for weight in weights.values())
                if abs(revised - sold) < 1e-12:
                    break
                sold = revised
            if sold > 0:
                post_cost_nav = 1.0 - fee_rate * sold
                nav *= post_cost_nav
                weights = {
                    symbol: min(weight, WEIGHT_CAP * post_cost_nav) / post_cost_nav
                    for symbol, weight in weights.items()
                }
                cap_sold_notional += sold
                cap_enforcement_trades += 1
            if weights:
                max_observed_close_weight = max(max_observed_close_weight, max(weights.values()))
        names = execute_on.get(index)
        if names is not None:
            new_weights = {name: TARGET_WEIGHT for name in names}
            traded = sum(abs(new_weights.get(name, 0.0) - weights.get(name, 0.0))
                         for name in set(weights) | set(new_weights))
            cost = traded * fee_bps / 10000.0
            nav *= max(0.0, 1.0 - cost)
            weights = new_weights
            max_observed_close_weight = max(max_observed_close_weight, max(weights.values(), default=0.0))
        returns.append((day, nav))
    return pd.Series({day: value for day, value in returns}, dtype=float), {
        "missing_held_position_days": missing_position_days,
        "forced_zero_exits_after_six_missing_sessions": forced_zero_exits,
        "cap_sold_notional_fraction": cap_sold_notional,
        "cap_enforcement_days": cap_enforcement_trades,
        "max_observed_close_weight": max_observed_close_weight,
    }


def stats(nav: pd.Series, start: date, end: date) -> dict:
    values = nav.loc[(nav.index >= start) & (nav.index <= end)]
    if len(values) < 2:
        return {"cagr": None, "max_drawdown": None, "sharpe": None, "total_return": None}
    growth = values.iloc[-1] / values.iloc[0]
    years = (values.index[-1] - values.index[0]).days / 365.25
    daily = values.pct_change().dropna()
    drawdown = values / values.cummax() - 1.0
    return {
        "start": values.index[0].isoformat(), "end": values.index[-1].isoformat(),
        "total_return": float(growth - 1.0),
        "cagr": float(growth ** (1.0 / years) - 1.0) if years > 0 and growth > 0 else -1.0,
        "max_drawdown": float(drawdown.min()),
        "sharpe": float(daily.mean() / daily.std() * np.sqrt(252)) if daily.std() > 0 else None,
    }


def aligned_stats(left: pd.Series, right: pd.Series, start: date, end: date) -> tuple[dict, dict]:
    dates = sorted(set(left.index).intersection(right.index))
    dates = [day for day in dates if start <= day <= end]
    return stats(left.reindex(dates), start, end), stats(right.reindex(dates), start, end)


def benchmark(path: Path) -> pd.Series:
    frame = pd.read_csv(path, parse_dates=["date"]).set_index("date")
    frame.index = frame.index.date
    return frame["close"].astype(float)


def main() -> None:
    days, panel, cik_at_day, invalid_rows = build_price_panel()
    days = [day for day in days if day <= DEV_END]
    panel = panel.loc[pd.to_datetime(days)]
    cik_at_day = {key: value for key, value in cik_at_day.items() if key[0] <= DEV_END}
    membership_days, membership_rows = read_memberships()
    signal_days = [day for index, day in enumerate(days)
                   if index >= 252 and index + 1 < len(days)
                   and (index + 1 == len(days) or (days[index + 1].year, days[index + 1].month) != (day.year, day.month))]
    signal_day_set = set(signal_days)
    ciks = {cik for (day, _symbol), cik in cik_at_day.items() if day in signal_day_set}
    sec_metrics = build_fundamentals(ciks, signal_days)
    targets, target_audit = build_targets(days, panel, cik_at_day, sec_metrics,
                                          membership_days, membership_rows)
    strategies, missing_data_audit, nav_series = {}, {}, {}
    for label, target_by_day in targets.items():
        strategies[label] = {}
        nav_series[label] = {}
        for bps in FEES_BPS:
            nav, missing_audit = simulate(days, panel, target_by_day, bps)
            nav_series[label][bps] = nav
            missing_data_audit[f"{label}_{bps}bp"] = missing_audit
            strategies[label][f"{bps}bp"] = {
                "development_2001_2015": stats(nav, date(2001, 1, 1), date(2015, 12, 31)),
                "validation_2016_2020": stats(nav, date(2016, 1, 1), DEV_END),
            }
    benchmark_results, benchmark_series = {}, {}
    for symbol in ("spy", "qqq"):
        series = benchmark(SCHWAB_DIR / f"{symbol}.csv")
        benchmark_series[symbol.upper()] = series
        benchmark_results[symbol.upper()] = {}
        for period, start, end in (("validation_2016_2020", date(2016, 1, 1), DEV_END),):
            _aligned_strategy, aligned_benchmark = aligned_stats(
                nav_series["quality_momentum"][5], series, start, end
            )
            benchmark_results[symbol.upper()][period] = aligned_benchmark
    aligned_comparisons = {}
    for name in strategies:
        aligned_comparisons[name] = {}
        for period, start, end in (("validation_2016_2020", date(2016, 1, 1), DEV_END),):
            aligned_comparisons[name][period] = {}
            for symbol, series in benchmark_series.items():
                aligned_comparisons[name][period][symbol] = {"benchmark": None}
                for bps in FEES_BPS:
                    strategy_stats, benchmark_stats = aligned_stats(
                        nav_series[name][bps], series, start, end
                    )
                    aligned_comparisons[name][period][symbol]["benchmark"] = benchmark_stats
                    aligned_comparisons[name][period][symbol][f"strategy_{bps}bp"] = strategy_stats
    result = {
        "version": "v41-growth-momentum-development-only",
        "data": {"source": "FINSABER V2 local daily prices", "start": days[0].isoformat(),
                 "end": days[-1].isoformat(), "symbols": len(panel.columns),
                 "development_cutoff": DEV_END.isoformat(),
                 "full_source_through": "2025-12-31; observations after cutoff are not evaluated in this iteration",
                 "invalid_price_rows_excluded": invalid_rows,
                 "membership_source": "local historical component snapshots; upstream provenance not verified",
                 "fundamental_source": "SEC companyfacts; observations filtered to filed date before signal date",
                 "return_basis": "split-adjusted close price return; dividends omitted for comparability with Schwab SPY/QQQ close"},
        "method": {"rebalance": "monthly, signal at month-end close, apply target at next session close",
                   "universe": "latest available historical S&P 500 snapshot as of signal date",
                   "momentum": "12-month price change ending 1 month before signal date",
                   "quality": "equal rank average of revenue growth, operating margin, FCF margin, and ROA",
                   "combined_score": "50% quality rank + 50% 12-1 momentum rank",
                   "quality_gate": "先保留财务质量综合排名前50%，再按12-1动量排序选50只",
                   "positions": POSITIONS, "per_stock_weight_cap_at_close": WEIGHT_CAP,
                   "rebalance_target_per_stock": TARGET_WEIGHT,
                   "cap_timing": "按每日收盘市值执行；盘中价格跳动仍可能短暂超限",
                   "transaction_cost": "5bp/10bp for each dollar traded; no leverage; unused cash remains cash",
                   "growth_score": "50% revenue growth, net income growth, and revenue growth acceleration ranks + 50% 12-1 momentum",
                   "split": "development 2001-2015, validation 2016-2020; no 2021+ observation is evaluated"},
        "signal_coverage": target_audit,
        "missing_data_audit": missing_data_audit,
        "strategies": strategies, "benchmarks": benchmark_results,
        "aligned_benchmark_comparisons": aligned_comparisons,
        "limitations": [
            "历史成分快照文件没有可核实的上游来源；成员覆盖和退市处理未达到正式验收标准。",
            "FINSABER 数据集授权标签为 other；当前只作本地研究，不宣称可商用。",
            "价格档案缺少独立退市收益字段；零价数据行已剔除，退市事件需进一步核实。",
            "基准与策略均使用拆股复权收盘价，不含股息；这是可比的价格回报，不是总回报。",
            "本轮只使用2001-2020开发与验证段；2021年后的行情不读取为策略结果。",
        ],
    }
    OUTPUT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"result": str(OUTPUT), "data": result["data"],
                      "signal_coverage": target_audit,
                      "missing_data_audit": missing_data_audit,
                      "validation_2016_2020": {
                          name: values["5bp"]["validation_2016_2020"] for name, values in strategies.items()
                      }, "benchmarks": benchmark_results,
                      "aligned_benchmark_comparisons": aligned_comparisons}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
