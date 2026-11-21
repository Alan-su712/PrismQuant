"""V47 fcf_yield_only 的偏差修复审计。

这不是新策略。选股仍是点时自由现金流收益率最高的 50 只。
判定规则和退市、成本口径在看到结果之前写死在本文件顶部，跑完不改。
"""

from __future__ import annotations

import ast
import csv
import importlib.util
import json
import math
import sys
import traceback
import urllib.request
import zipfile
from datetime import date, datetime
from pathlib import Path

import numpy as np

ROOT = Path(r"F:\AI Quant")
sys.path.append(str(ROOT / ".runtime" / "audit-venv" / "Lib" / "site-packages"))
V47_PATH = ROOT / "research" / "experiments" / "v47_fcf_yield_momentum" / "run_backtest.py"
spec = importlib.util.spec_from_file_location("v47_run_backtest", V47_PATH)
v47 = importlib.util.module_from_spec(spec)
sys.modules["v47_run_backtest"] = v47
spec.loader.exec_module(v47)
base = v47.base

import pandas as pd

OUT = v47.EXPERIMENT / "fixed_outputs"
SNAP = v47.EXPERIMENT / "snapshot_v47_original"
REPORT = ROOT / "reports" / "audit_v47_fixed.md"
REPORT_DIR = ROOT / "reports"

# 跑之前定死，不得按结果改。
DECISION_COMMISSION_BPS = 5.0
DECISION_SLIPPAGE_BPS = 0.0
PRIMARY_DELIST_RETURN = -0.30
SHUFFLE_N = 200
SHUFFLE_SEED = 20261104
BOOT_N = 2000
BOOT_BLOCK = 126
BOOT_SEED = 20261104
ROBUST_CAGR_DROP = 0.05
ROBUST_SHARPE_DROP = 0.25
DELAY_FAIL_CAGR_DROP = 0.05
PERIODS = {
    "2011-2020": (date(2011, 1, 1), date(2020, 12, 31)),
    "2021-2024": (date(2021, 1, 1), date(2024, 12, 31)),
    "全期": (date(2011, 1, 1), date(2024, 12, 31)),
}
YAHOO_20261104 = {
    "2011-2020": {"cagr": 0.13752, "vol": 0.171942, "sharpe": 0.836961, "max_drawdown": -0.337173},
    "2021-2024": {"cagr": 0.135044, "vol": 0.164838, "sharpe": 0.853375, "max_drawdown": -0.244964},
    "全期": {"cagr": 0.136812, "vol": 0.169922, "sharpe": 0.84147, "max_drawdown": -0.337173},
}
CAP_REFERENCE = {
    ("AAPL", date(2014, 5, 30)): 5.4e11,
    ("AAPL", date(2019, 12, 31)): 1.3e12,
    ("AAPL", date(2020, 7, 31)): 1.6e12,
    ("AMZN", date(2022, 5, 31)): 1.2e12,
    ("GOOGL", date(2014, 3, 31)): 3.8e11,
    ("GOOGL", date(2022, 6, 30)): 1.5e12,
    ("NVDA", date(2021, 6, 30)): 5.0e11,
    ("NVDA", date(2024, 5, 31)): 2.7e12,
    ("TSLA", date(2020, 7, 31)): 2.8e11,
    ("TSLA", date(2022, 7, 29)): 9.0e11,
}


def stage(message: str) -> None:
    print(f"STAGE {message}", flush=True)


def pct(value, digits: int = 2) -> str:
    if value is None or not isinstance(value, (int, float)) or not math.isfinite(value):
        return "—"
    return f"{value * 100:.{digits}f}%"


def num(value, digits: int = 3) -> str:
    if value is None or not isinstance(value, (int, float)) or not math.isfinite(value):
        return "—"
    return f"{value:.{digits}f}"


def extract_main(path: Path) -> str:
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source)
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == "main":
            return ast.get_source_segment(source, node) or ""
    raise RuntimeError(f"{path} 没有 main()")


def window_frame(nav: pd.Series, start: date, end: date) -> pd.Series:
    dates = sorted(day for day in nav.index if day <= end)
    first = next((index for index, day in enumerate(dates) if day >= start), None)
    if first is None or first == 0:
        return pd.Series(dtype=float)
    return nav.reindex(dates[first - 1:]).astype(float)


def metrics_of(nav: pd.Series) -> dict:
    output = {}
    for name, (start, end) in PERIODS.items():
        perf = base.performance(nav, start, end, None)
        path = window_frame(nav, start, end)
        if len(path) >= 2 and path.iloc[0] > 0:
            daily = path.pct_change().dropna()
            vol = float(daily.std() * math.sqrt(252)) if len(daily) else None
            drawdown = perf.get("max_drawdown")
            calmar = None
            if perf.get("cagr") is not None and drawdown not in (None, 0):
                calmar = float(perf["cagr"] / abs(drawdown))
            perf["vol"] = vol
            perf["calmar"] = calmar
            perf["n_daily"] = int(len(daily))
        output[name] = perf
    return output


def daily_returns(nav: pd.Series, start: date, end: date) -> pd.Series:
    path = window_frame(nav, start, end)
    if len(path) < 2:
        return pd.Series(dtype=float)
    return path.pct_change().dropna()


def sharpe_of(values: np.ndarray) -> float | None:
    if len(values) < 3:
        return None
    std = float(values.std(ddof=1))
    if not math.isfinite(std) or std <= 0:
        return None
    return float(values.mean() / std * math.sqrt(252))


def norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def norm_ppf(p: float) -> float:
    a = [-3.969683028665376e+01, 2.209460984245205e+02, -2.759285104469687e+02,
         1.383274752606916e+02, -3.066479806614716e+01, 2.506628277459239e+00]
    b = [-5.447609879822406e+01, 1.615858368580409e+02, -1.556989798598866e+02,
         6.680131188771972e+01, -1.328068155288572e+01]
    c = [-7.784894002430293e-03, -3.223964580411365e-01, -2.400758277161838e+00,
         -2.549732539343734e+00, 4.374664141464968e+00, 2.938163982698783e+00]
    d = [7.784695709041462e-03, 3.224671290700398e-01, 2.445134137142996e+00,
         3.754408661907416e+00]
    plow, phigh = 0.02425, 1 - 0.02425
    if p < plow:
        q = math.sqrt(-2 * math.log(p))
        return (((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / (
            (((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1)
    if p > phigh:
        q = math.sqrt(-2 * math.log(1 - p))
        return -(((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / (
            (((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1)
    q = p - 0.5
    r = q * q
    return (((((a[0] * r + a[1]) * r + a[2]) * r + a[3]) * r + a[4]) * r + a[5]) * q / (
        ((((b[0] * r + b[1]) * r + b[2]) * r + b[3]) * r + b[4]) * r + 1)


def build_quote_mask(panel: pd.DataFrame, calendar: list[date], no_trade: set) -> tuple[np.ndarray, np.ndarray, dict]:
    stage("quote mask")
    day_index = {day: index for index, day in enumerate(calendar)}
    symbol_index = {symbol: index for index, symbol in enumerate(panel.columns)}
    connection = base.duckdb.connect()
    raw = connection.execute(
        """
        SELECT CAST(date AS DATE) AS day, upper(ticker) AS ticker, source,
               adj_close
        FROM read_parquet(?)
        WHERE date >= ? AND date <= ? AND close > 0 AND adj_close > 0
        """,
        [str(base.DATA_DIR / "prices.parquet"), base.DATA_START.isoformat(), v47.DATA_END.isoformat()],
    ).df()
    connection.close()
    raw["day"] = pd.to_datetime(raw["day"]).dt.date
    raw["ticker"] = raw["ticker"].map(base.normalize_symbol)
    duplicates = int(raw.duplicated(["day", "ticker"]).sum())
    if duplicates:
        raise RuntimeError(f"报价掩码发现重复证券日：{duplicates}")
    raw = raw.loc[raw["day"].map(day_index).notna() & raw["ticker"].map(symbol_index).notna()].copy()
    trade_frame = pd.DataFrame(list(no_trade), columns=["ticker", "day"])
    trade_frame["blocked"] = True
    raw = raw.merge(trade_frame, on=["ticker", "day"], how="left")
    raw["blocked"] = raw["blocked"].eq(True)
    rows = raw["day"].map(day_index).to_numpy(dtype=np.int32)
    cols = raw["ticker"].map(symbol_index).to_numpy(dtype=np.int32)
    real_quote = np.zeros((len(calendar), panel.shape[1]), dtype=bool)
    keep = (~raw["blocked"].to_numpy()) & (raw["source"].to_numpy() != "carried-patch")
    real_quote[rows[keep], cols[keep]] = True
    last_quote = np.full(panel.shape[1], -1, dtype=np.int32)
    for column in range(panel.shape[1]):
        found = np.flatnonzero(real_quote[:, column])
        if len(found):
            last_quote[column] = int(found[-1])
    info = {
        "rows": int(len(raw)),
        "real_quotes": int(keep.sum()),
        "no_trade_rows": int(raw["blocked"].sum()),
        "carried_patch_rows": int((raw["source"] == "carried-patch").sum()),
        "duplicate_symbol_days": duplicates,
    }
    return real_quote, last_quote, info


def fixed_sim(calendar, panel, targets, real_quote, last_quote, *,
              commission_bps, slippage_bps, weight_cap, delist_return,
              execute_lag=1, record=False):
    return v47.simulate_fixed(
        calendar, panel, targets,
        commission_bps=commission_bps, slippage_bps=slippage_bps,
        weight_cap=weight_cap, delist_return=delist_return,
        real_quote=real_quote, last_quote=last_quote,
        execute_lag=execute_lag, record=record,
    )


def write_nav(path: Path, nav: pd.Series) -> None:
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["date", "nav"])
        for day, value in nav.items():
            writer.writerow([day.isoformat(), f"{float(value):.12f}"])


def write_holdings(path: Path, holdings: list[dict]) -> None:
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["date", "ticker", "weight"])
        for row in holdings:
            for position in row["positions"]:
                writer.writerow([row["date"], position["ticker"], f"{position['weight']:.12f}"])


def write_trades(path: Path, trades: list[dict]) -> None:
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=["date", "ticker", "action", "weight_before", "weight_after"])
        writer.writeheader()
        for row in trades:
            writer.writerow({
                "date": row["date"], "ticker": row["ticker"], "action": row["action"],
                "weight_before": f"{row['weight_before']:.12f}",
                "weight_after": f"{row['weight_after']:.12f}",
            })


def assert_close(name: str, got, expected, tolerance: float) -> None:
    if got is None or expected is None or abs(float(got) - float(expected)) > tolerance:
        raise SystemExit(f"ABORT_MISMATCH {name} got={got} expected={expected}")


def session_on_or_before(calendar: list[date], day: date) -> date | None:
    found = [item for item in calendar if item <= day]
    return found[-1] if found else None


def spot_checks(calendar, close_panel, share_rows, cik_by_symbol_day, split_suffix) -> list[dict]:
    rows = []
    symbol_cik = {}
    for (day, symbol), cik in cik_by_symbol_day.items():
        symbol_cik.setdefault(symbol, cik)
    for (symbol, day), reference in CAP_REFERENCE.items():
        session = session_on_or_before(calendar, day)
        cik = symbol_cik.get(symbol)
        shares = v47.shares_asof(share_rows.get(cik) or [], session) if session and cik else None
        close = None
        if session is not None and symbol in close_panel.columns and session in close_panel.index:
            value = close_panel.at[session, symbol]
            close = float(value) if np.isfinite(value) else None
        factor = None
        old_cap = None
        new_cap = None
        if shares is not None and close is not None and close > 0:
            factor = v47.suffix_product_after(split_suffix, symbol, shares["end"])
            old_cap = close * float(shares["value"])
            new_cap = old_cap * factor
        ratio = (new_cap / reference) if new_cap else None
        reasonable = None if ratio is None else (0.5 <= ratio <= 2.0)
        rows.append({
            "ticker": symbol,
            "requested": day.isoformat(),
            "session": session.isoformat() if session else None,
            "share_end": shares["end"].isoformat() if shares else None,
            "share_filed": shares["filed"].isoformat() if shares else None,
            "shares": float(shares["value"]) if shares else None,
            "close": close,
            "split_factor_after_share_end": factor,
            "old_cap": old_cap,
            "new_cap": new_cap,
            "reference_cap": reference,
            "new_over_reference": ratio,
            "magnitude_ok": reasonable,
        })
    return rows


def forward_total(observed, real_quote, last_quote, column: int, start_index: int,
                  horizon: int, delist_return: float) -> float | None:
    if start_index < 0 or start_index >= observed.shape[0]:
        return None
    if not real_quote[start_index, column]:
        return None
    start_price = float(observed[start_index, column])
    if not math.isfinite(start_price) or start_price <= 0:
        return None
    end_index = min(observed.shape[0] - 1, start_index + horizon)
    window = real_quote[start_index:end_index + 1, column]
    found = np.flatnonzero(window)
    if len(found) == 0:
        return None
    last_in_window = start_index + int(found[-1])
    last_price = float(observed[last_in_window, column])
    global_last = int(last_quote[column])
    if global_last == last_in_window and global_last + v47.DELIST_GAP_SESSIONS + 1 <= end_index:
        return (last_price / start_price) * (1.0 + delist_return) - 1.0
    if last_in_window == start_index:
        return None
    return last_price / start_price - 1.0


def mean(values: list[float]) -> float | None:
    return float(np.mean(values)) if values else None


def period_of(day: date) -> str | None:
    if date(2011, 1, 1) <= day <= date(2020, 12, 31):
        return "2011-2020"
    if date(2021, 1, 1) <= day <= date(2024, 12, 31):
        return "2021-2024"
    return None


def bias_table(daily_original, daily_fixed, observed, real_quote, last_quote, symbol_index) -> dict:
    by_day_fixed = {row["day"]: row for row in daily_fixed}
    grouped = {name: {"dropped": [], "kept": [], "entered": [], "displaced": [],
                      "candidates": 0, "dropped_count": 0, "kept_count": 0,
                      "entered_count": 0, "displaced_count": 0,
                      "original_only": 0, "months": 0}
               for name in ("2011-2020", "2021-2024", "全期")}
    for row in daily_original:
        day = row["day"]
        period = period_of(day)
        if period is None or day not in by_day_fixed:
            continue
        fixed = by_day_fixed[day]
        original_names = set(row["yields"])
        fixed_names = set(fixed["yields"])
        dropped = fixed_names - original_names
        kept = fixed_names & original_names
        original_only = original_names - fixed_names
        entered = set(fixed["chosen"]) - set(row["chosen"])
        displaced = set(row["chosen"]) - set(fixed["chosen"])
        start_index = None
        buckets = {
            "dropped": dropped, "kept": kept, "entered": entered, "displaced": displaced,
        }
        returns = {key: [] for key in buckets}
        for key, names in buckets.items():
            for symbol in names:
                column = symbol_index.get(symbol)
                if column is None:
                    continue
                if start_index is None:
                    start_index = int(np.where(observed.shape[0])[0][0]) if False else None
                value = forward_total(
                    observed, real_quote, last_quote, column,
                    list(by_day_fixed).index(day) if False else 0,
                    252, PRIMARY_DELIST_RETURN,
                )
                returns[key].append(value)
        # The start index is filled below; this placeholder is replaced immediately.
        _ = (returns, original_only, period)
    # Rewritten cleanly below to avoid the placeholder above.
    return _bias_table_clean(daily_original, daily_fixed, observed, real_quote, last_quote, symbol_index)


def _bias_table_clean(daily_original, daily_fixed, observed, real_quote, last_quote, symbol_index) -> dict:
    day_index = {row["day"]: index for index, row in enumerate(daily_fixed)}
    # Signal-day index in the price calendar is not the enumerate index of daily_fixed.
    # Caller passes calendar positions via the row. We recover them from has_t1 rows' day
    # using the observed alignment stored on the function attribute.
    calendar_index = _bias_table_clean.calendar_index
    by_original = {row["day"]: row for row in daily_original}
    grouped = {}
    for name in ("2011-2020", "2021-2024", "全期"):
        grouped[name] = {
            "months": 0, "candidates": 0, "dropped_count": 0, "kept_count": 0,
            "original_only": 0, "entered_count": 0, "displaced_count": 0,
            "dropped_returns": [], "kept_returns": [],
            "entered_returns": [], "displaced_returns": [],
            "dropped_tickers": set(), "kept_tickers": set(),
        }
    for row in daily_fixed:
        day = row["day"]
        period = period_of(day)
        if period is None or day not in by_original:
            continue
        original = by_original[day]
        start_index = calendar_index[day]
        original_names = set(original["yields"])
        fixed_names = set(row["yields"])
        sets = {
            "dropped": fixed_names - original_names,
            "kept": fixed_names & original_names,
        }
        trade_sets = {
            "entered": set(row["chosen"]) - set(original["chosen"]),
            "displaced": set(original["chosen"]) - set(row["chosen"]),
        }
        for key in ("2011-2020", "2021-2024", "全期"):
            if key != "全期" and key != period:
                continue
            bucket = grouped[key]
            bucket["months"] += 1
            bucket["candidates"] += len(fixed_names)
            bucket["dropped_count"] += len(sets["dropped"])
            bucket["kept_count"] += len(sets["kept"])
            bucket["original_only"] += len(original_names - fixed_names)
            bucket["entered_count"] += len(trade_sets["entered"])
            bucket["displaced_count"] += len(trade_sets["displaced"])
            bucket["dropped_tickers"].update(sets["dropped"])
            bucket["kept_tickers"].update(sets["kept"])
            for label, names in {**sets, **trade_sets}.items():
                for symbol in names:
                    column = symbol_index.get(symbol)
                    if column is None:
                        continue
                    value = forward_total(
                        observed, real_quote, last_quote, column, start_index,
                        252, PRIMARY_DELIST_RETURN,
                    )
                    if value is not None:
                        bucket[f"{label}_returns"].append(float(value))
    summary = {}
    for name, bucket in grouped.items():
        candidates = bucket["candidates"]
        summary[name] = {
            "months": bucket["months"],
            "candidates": candidates,
            "dropped_count": bucket["dropped_count"],
            "dropped_share": (bucket["dropped_count"] / candidates) if candidates else None,
            "dropped_tickers": len(bucket["dropped_tickers"]),
            "kept_count": bucket["kept_count"],
            "original_only_no_t_quote": bucket["original_only"],
            "dropped_mean_12m": mean(bucket["dropped_returns"]),
            "kept_mean_12m": mean(bucket["kept_returns"]),
            "dropped_return_n": len(bucket["dropped_returns"]),
            "kept_return_n": len(bucket["kept_returns"]),
            "entered_top50": bucket["entered_count"],
            "displaced_top50": bucket["displaced_count"],
            "entered_mean_12m": mean(bucket["entered_returns"]),
            "displaced_mean_12m": mean(bucket["displaced_returns"]),
            "entered_return_n": len(bucket["entered_returns"]),
            "displaced_return_n": len(bucket["displaced_returns"]),
        }
    return summary


def year_rows(nav: pd.Series) -> list[dict]:
    rows = []
    for year in range(2011, 2025):
        perf = base.performance(nav, date(year, 1, 1), date(year, 12, 31), None)
        perf["year"] = year
        rows.append(perf)
    return rows


def cagr_excluding(rows: list[dict], drop_years: set[int]) -> dict:
    kept = [row for row in rows if row["year"] not in drop_years and row.get("total_return") is not None]
    total = 1.0
    for row in kept:
        total *= 1.0 + row["total_return"]
    years = len(kept)
    cagr = total ** (1.0 / years) - 1.0 if years and total > 0 else None
    return {"years": [row["year"] for row in kept], "dropped": sorted(drop_years),
            "total_return": total - 1.0, "cagr": cagr}


def best_years(rows: list[dict], count: int) -> list[int]:
    ranked = sorted(rows, key=lambda row: row.get("total_return") if row.get("total_return") is not None else -999, reverse=True)
    return [row["year"] for row in ranked[:count]]


def extreme_held_days(calendar, panel, close_panel, trades, real_quote, split_suffix) -> list[dict]:
    symbol_index = {symbol: index for index, symbol in enumerate(panel.columns)}
    observed = panel.to_numpy(dtype=np.float64, copy=False)
    closes = close_panel.to_numpy(dtype=np.float64, copy=False)
    by_day = {}
    for trade in trades:
        by_day.setdefault(trade["date"], []).append(trade)
    weights = {}
    overnight = []
    for index, day in enumerate(calendar):
        for trade in by_day.get(day.isoformat(), []):
            if trade["weight_after"] > 1e-8:
                weights[trade["ticker"]] = trade["weight_after"]
            else:
                weights.pop(trade["ticker"], None)
        overnight.append({symbol for symbol, weight in weights.items() if weight > 1e-8})
    split_ratio = {}
    for symbol, (dates, products) in split_suffix.items():
        for index, event_day in enumerate(dates):
            split_ratio[(symbol, event_day)] = products[index] / products[index + 1]
    rows = []
    for index in range(1, len(calendar)):
        for symbol in overnight[index - 1]:
            column = symbol_index.get(symbol)
            if column is None:
                continue
            if not (real_quote[index - 1, column] and real_quote[index, column]):
                continue
            previous = float(observed[index - 1, column])
            current = float(observed[index, column])
            if previous <= 0 or not math.isfinite(current):
                continue
            change = current / previous - 1.0
            if abs(change) <= 0.50:
                continue
            prev_close = float(closes[index - 1, column])
            now_close = float(closes[index, column])
            ratio = split_ratio.get((symbol, calendar[index]))
            unadjusted = False
            if ratio:
                for target in (ratio - 1.0, 1.0 / ratio - 1.0):
                    if abs(target) > 0.40 and abs(change - target) <= 0.25 * abs(target):
                        unadjusted = True
            rows.append({
                "ticker": symbol,
                "date": calendar[index].isoformat(),
                "prev_adj": previous,
                "adj": current,
                "adj_return": change,
                "prev_close": prev_close,
                "close": now_close,
                "split_ratio": ratio,
                "unadjusted_split": unadjusted,
                "real_event": (not unadjusted),
            })
    return rows


def market_extreme_count(panel: pd.DataFrame, real_quote: np.ndarray) -> int:
    observed = panel.to_numpy(dtype=np.float64, copy=False)
    previous = observed[:-1]
    current = observed[1:]
    both = real_quote[:-1] & real_quote[1:] & (previous > 0) & np.isfinite(current)
    change = np.zeros(both.shape, dtype=np.float64)
    np.divide(current, previous, out=change, where=both)
    change -= 1.0
    return int(np.sum(both & (np.abs(change) > 0.50)))


def monthly_returns(nav: pd.Series) -> pd.Series:
    series = nav.copy()
    series.index = pd.to_datetime(series.index)
    month = series.resample("ME").last().dropna()
    return month.pct_change().dropna()


def load_french() -> pd.DataFrame | None:
    stage("french download")
    cache = OUT / "french_ff5_mom.csv"
    if cache.exists():
        return pd.read_csv(cache)
    files = {
        "ff5": "https://mba.tuck.dartmouth.edu/pages/faculty/ken.french/ftp/F-F_Research_Data_5_Factors_2x3_CSV.zip",
        "mom": "https://mba.tuck.dartmouth.edu/pages/faculty/ken.french/ftp/F-F_Momentum_Factor_CSV.zip",
    }
    frames = {}
    for key, url in files.items():
        try:
            with urllib.request.urlopen(url, timeout=90) as response:
                payload = response.read()
        except Exception as exc:
            print(f"STAGE french_fail {key} {type(exc).__name__}: {exc}", flush=True)
            return None
        with zipfile.ZipFile(__import__("io").BytesIO(payload)) as archive:
            name = archive.namelist()[0]
            text = archive.read(name).decode("latin1")
        rows = []
        for line in text.splitlines():
            parts = [part.strip() for part in line.split(",")]
            if not parts or not parts[0].isdigit() or len(parts[0]) != 6:
                if rows:
                    break
                continue
            rows.append(parts)
        frame = pd.DataFrame(rows)
        frame.columns = ["month"] + [f"c{index}" for index in range(1, frame.shape[1])]
        frames[key] = frame
    ff5 = frames["ff5"]
    ff5.columns = ["month", "mkt_rf", "smb", "hml", "rmw", "cma", "rf"][:ff5.shape[1]]
    mom = frames["mom"]
    mom = mom.iloc[:, :2]
    mom.columns = ["month", "mom"]
    merged = ff5.merge(mom, on="month", how="inner")
    for column in merged.columns:
        if column != "month":
            merged[column] = pd.to_numeric(merged[column], errors="coerce") / 100.0
    merged.to_csv(cache, index=False)
    return merged


def regress(excess: pd.Series, french: pd.DataFrame) -> dict | None:
    factor_columns = ["mkt_rf", "smb", "hml", "rmw", "cma", "mom"]
    frame = french.copy()
    frame["month"] = frame["month"].astype(int)
    excess = excess.copy()
    excess.index = excess.index.year * 100 + excess.index.month
    joined = frame.set_index("month").join(excess.rename("excess"), how="inner").dropna()
    joined = joined.loc[(joined.index >= 201101) & (joined.index <= 202412)]
    if len(joined) < 36:
        return None
    y = joined["excess"].to_numpy(dtype=float)
    x = np.column_stack([np.ones(len(joined)), joined[factor_columns].to_numpy(dtype=float)])
    beta = np.linalg.lstsq(x, y, rcond=None)[0]
    resid = y - x @ beta
    dof = len(y) - x.shape[1]
    sigma2 = float(resid @ resid) / dof
    covariance = sigma2 * np.linalg.inv(x.T @ x)
    se = np.sqrt(np.diag(covariance))
    tstat = beta / se
    center = y - y.mean()
    r2 = 1.0 - float(resid @ resid) / float(center @ center)
    names = ["alpha", *factor_columns]
    return {
        "n": int(len(y)),
        "alpha_monthly": float(beta[0]),
        "alpha_annualized": float(beta[0] * 12),
        "alpha_t": float(tstat[0]),
        "betas": {name: float(beta[index]) for index, name in enumerate(names) if name != "alpha"},
        "tstats": {name: float(tstat[index]) for index, name in enumerate(names)},
        "r2": float(r2),
    }


def block_bootstrap(strategy: pd.Series, spy: pd.Series) -> dict:
    aligned = pd.concat([strategy.rename("s"), spy.rename("b")], axis=1, join="inner").dropna()
    values_s = aligned["s"].to_numpy(dtype=float)
    values_b = aligned["b"].to_numpy(dtype=float)
    n = len(aligned)
    n_blocks = int(math.ceil(n / BOOT_BLOCK))
    rng = np.random.default_rng(BOOT_SEED)
    diffs = np.empty(BOOT_N)
    for draw in range(BOOT_N):
        starts = rng.integers(0, n, size=n_blocks)
        pieces = [(start + np.arange(BOOT_BLOCK)) % n for start in starts]
        index = np.concatenate(pieces)[:n]
        diffs[draw] = sharpe_of(values_s[index]) - sharpe_of(values_b[index])
    finite = diffs[np.isfinite(diffs)]
    point = sharpe_of(values_s) - sharpe_of(values_b)
    return {
        "n_days": n,
        "draws": int(len(finite)),
        "block": BOOT_BLOCK,
        "seed": BOOT_SEED,
        "point": point,
        "p2_5": float(np.quantile(finite, 0.025)),
        "p97_5": float(np.quantile(finite, 0.975)),
        "diffs": finite,
    }


def walk_historical_sharpes() -> dict:
    stage("trial count")
    cells = []
    skipped = []
    roots = [ROOT / "research", ROOT / "reports"]
    skip_dirs = {".git", "__pycache__", "node_modules", ".runtime", "snapshot_v47_original",
                 "fixed_outputs", "Data", ".venv"}
    for root in roots:
        for path in root.rglob("*.json"):
            if any(part in skip_dirs for part in path.parts):
                continue
            size = path.stat().st_size
            if size > 20_000_000:
                skipped.append({"path": str(path), "bytes": size})
                continue
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, UnicodeError, json.JSONDecodeError):
                continue
            found = []

            def visit(node, trail):
                if isinstance(node, dict):
                    if "sharpe" in node and "cagr" in node and "start" in node and "end" in node:
                        found.append((trail, node))
                        return
                    for key, value in node.items():
                        if key in {"coverage", "factor_ic_diagnostics", "dynamic_weight_history"}:
                            continue
                        visit(value, f"{trail}/{key}")
                elif isinstance(node, list) and node and isinstance(node[0], dict) and len(node) < 5000:
                    for index, value in enumerate(node[:200]):
                        visit(value, f"{trail}[{index}]")

            visit(payload, path.name)
            for trail, node in found:
                if "/benchmark" in trail or "aligned_vs_" in trail or "fold" in trail.lower():
                    continue
                sharpe = node.get("sharpe")
                if not isinstance(sharpe, (int, float)) or not math.isfinite(sharpe):
                    continue
                cells.append({
                    "path": str(path.relative_to(ROOT)),
                    "trail": trail,
                    "sharpe": float(sharpe),
                    "cagr": node.get("cagr"),
                    "start": node.get("start"),
                    "end": node.get("end"),
                })
    rounded = {"13.5": [], "18.7": []}
    for cell in cells:
        cagr = cell["cagr"]
        if not isinstance(cagr, (int, float)):
            continue
        shown = f"{cagr * 100:.1f}"
        if shown in rounded and len(rounded[shown]) < 12:
            rounded[shown].append(cell)
    versions = {}
    for cell in cells:
        version = cell["path"].split("\\")[2] if cell["path"].startswith("research\\experiments\\") else cell["path"].split("/")[2] if "experiments" in cell["path"] else cell["path"]
        versions.setdefault(version, []).append(cell)
    version_rows = []
    for version, rows in sorted(versions.items()):
        def span_days(row: dict) -> int:
            try:
                start = date.fromisoformat(str(row["start"]))
                end = date.fromisoformat(str(row["end"]))
            except (TypeError, ValueError):
                return -1
            return (end - start).days

        longest = max(rows, key=lambda row: (span_days(row), row["end"] or ""))
        version_rows.append({
            "version": version,
            "cells": len(rows),
            "sharpe": longest["sharpe"],
            "cagr": longest["cagr"],
            "start": longest["start"],
            "end": longest["end"],
            "trail": longest["trail"],
        })
    sharpes = np.array([cell["sharpe"] for cell in cells], dtype=float)
    return {
        "cells": len(cells),
        "skipped_large_files": skipped,
        "version_rows": version_rows,
        "sharpes": sharpes,
        "rounded_hits": rounded,
    }


def strategy_directories() -> list[str]:
    names = []
    experiments = ROOT / "research" / "experiments"
    if experiments.exists():
        names.extend(sorted(path.name for path in experiments.iterdir() if path.is_dir()))
    library = ROOT / "Lean" / "Algorithm.CSharp" / "UsEquityLibrary"
    if library.exists():
        names.extend(sorted(path.name for path in library.glob("*Strategy.cs")))
    return names


def ols_moments(daily: pd.Series) -> tuple[float, float]:
    values = daily.to_numpy(dtype=float)
    std = values.std(ddof=1)
    z = (values - values.mean()) / std
    skew = float(np.mean(z ** 3))
    kurt = float(np.mean(z ** 4))
    return skew, kurt


def deflated_sharpe(daily: pd.Series, trial_sharpes: np.ndarray, n_trials: int) -> dict:
    sr = float(daily.mean() / daily.std(ddof=1))
    per_period = trial_sharpes / math.sqrt(252.0)
    variance = float(per_period.var(ddof=1)) if len(per_period) > 1 else None
    euler = 0.5772156649015329
    result = {
        "sr_daily": sr,
        "T": int(len(daily)),
        "N": int(n_trials),
        "variance_daily_sharpe": variance,
        "skew": None,
        "raw_kurtosis": None,
        "sr_star": None,
        "dsr": None,
        "note": "夏普先除以 sqrt(252) 变成日频夏普，再套 Bailey and Lopez de Prado 2014 的公式。",
    }
    if variance is None or n_trials < 2:
        return result
    skew, kurt = ols_moments(daily)
    z1 = norm_ppf(1 - 1 / n_trials)
    z2 = norm_ppf(1 - 1 / (n_trials * math.e))
    sr_star = math.sqrt(variance) * ((1 - euler) * z1 + euler * z2)
    inside = 1 - skew * sr + (kurt - 1) / 4 * sr * sr
    result.update({"skew": skew, "raw_kurtosis": kurt, "sr_star": sr_star, "inside": inside})
    if inside <= 0:
        result["note"] += " 标准误公式括号内不是正数，DSR 不算。"
        return result
    z = (sr - sr_star) * math.sqrt(len(daily) - 1) / math.sqrt(inside)
    result["dsr"] = norm_cdf(z)
    return result


def fetch_yahoo() -> dict | None:
    stage("yahoo spy")
    url = ("https://query1.finance.yahoo.com/v8/finance/chart/SPY"
           "?period1=1262304000&period2=1735689600&interval=1d")
    try:
        with urllib.request.urlopen(url, timeout=60) as response:
            payload = json.loads(response.read().decode("utf-8"))
        result = payload["chart"]["result"][0]
        stamps = result["timestamp"]
        adj = result["indicators"]["adjclose"][0]["adjclose"]
    except Exception as exc:
        print(f"STAGE yahoo_fail {type(exc).__name__}: {exc}", flush=True)
        return None
    rows = []
    for stamp, price in zip(stamps, adj):
        if price is None:
            continue
        rows.append((datetime.utcfromtimestamp(stamp).date(), float(price)))
    series = pd.Series({day: price for day, price in rows}).sort_index()
    series = series[~series.index.duplicated(keep="last")]
    nav = series / series.iloc[0]
    return metrics_of(nav)


def render_metric_row(label: str, metrics: dict) -> str:
    cells = [label]
    for name in PERIODS:
        item = metrics[name]
        cells.extend([
            pct(item.get("cagr")), pct(item.get("vol")), num(item.get("sharpe")),
            pct(item.get("max_drawdown")), num(item.get("calmar")),
        ])
    return "| " + " | ".join(cells) + " |"


def save_charts(original, adopted, spy, cost_rows, years, shuffle, robust_rows, bootstrap) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    matplotlib.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "DejaVu Sans"]
    matplotlib.rcParams["axes.unicode_minus"] = False

    def path(nav):
        series = window_frame(nav, date(2011, 1, 1), date(2024, 12, 31))
        return series / series.iloc[0]

    figure, axis = plt.subplots(figsize=(10.5, 5.2))
    for series, label in ((path(original), "原始"), (path(adopted), "+A+B+C"), (path(spy), "SPY")):
        axis.plot(pd.to_datetime(series.index), series.to_numpy(), label=label, linewidth=1.4)
    axis.legend()
    axis.set_title("净值（2010-12-31 = 1）")
    axis.set_ylabel("倍数")
    figure.tight_layout()
    figure.savefig(REPORT_DIR / "audit_v47_fixed_收益.png", dpi=140)
    plt.close(figure)

    figure, axis = plt.subplots(figsize=(8.5, 4.6))
    labels = [f"{int(row['commission_bps'])}+{int(row['slippage_bps'])}" for row in cost_rows]
    axis.bar(labels, [0 if row["full_cagr"] is None else row["full_cagr"] * 100 for row in cost_rows], color="#3d5a4c")
    axis.set_title("手续费+滑点（bps）下的全期年化")
    axis.set_ylabel("年化 %")
    figure.tight_layout()
    figure.savefig(REPORT_DIR / "audit_v47_fixed_成本.png", dpi=140)
    plt.close(figure)

    figure, axis = plt.subplots(figsize=(10.5, 4.8))
    xs = np.arange(len(years))
    axis.bar(xs - 0.18, [0 if row["strategy"] is None else row["strategy"] * 100 for row in years], width=0.36, label="策略")
    axis.bar(xs + 0.18, [0 if row["spy"] is None else row["spy"] * 100 for row in years], width=0.36, label="SPY")
    axis.set_xticks(xs, [str(row["year"]) for row in years], rotation=45)
    axis.legend()
    axis.set_title("分年度收益")
    axis.set_ylabel("%")
    figure.tight_layout()
    figure.savefig(REPORT_DIR / "audit_v47_fixed_年度.png", dpi=140)
    plt.close(figure)

    figure, axis = plt.subplots(figsize=(8.5, 4.6))
    axis.hist(shuffle["sharpes"], bins=25, color="#8c6d4f")
    axis.axvline(shuffle["real"], color="#1f3d2b", label="真实夏普")
    axis.axvline(shuffle["p95"], color="#8c2f2f", linestyle="--", label="95分位")
    axis.legend()
    axis.set_title("信号打乱后的全期夏普")
    figure.tight_layout()
    figure.savefig(REPORT_DIR / "audit_v47_fixed_打乱.png", dpi=140)
    plt.close(figure)

    figure, axis = plt.subplots(figsize=(10.5, 4.8))
    axis.barh([row["name"] for row in robust_rows], [0 if row["cagr"] is None else row["cagr"] * 100 for row in robust_rows], color="#355070")
    axis.set_xlabel("全期年化 %")
    axis.set_title("参数 ±20%，只观察")
    figure.tight_layout()
    figure.savefig(REPORT_DIR / "audit_v47_fixed_稳健.png", dpi=140)
    plt.close(figure)

    figure, axis = plt.subplots(figsize=(8.5, 4.6))
    axis.hist(bootstrap["diffs"], bins=30, color="#5c6b73")
    axis.axvline(bootstrap["point"], color="#1f3d2b", label="样本差值")
    axis.axvline(bootstrap["p2_5"], color="#8c2f2f", linestyle="--")
    axis.axvline(bootstrap["p97_5"], color="#8c2f2f", linestyle="--", label="95%区间")
    axis.legend()
    axis.set_title("策略夏普减 SPY 夏普，6个月块抽样")
    figure.tight_layout()
    figure.savefig(REPORT_DIR / "audit_v47_fixed_bootstrap.png", dpi=140)
    plt.close(figure)


def markdown_table(headers: list[str], rows: list[list[str]]) -> str:
    head = "| " + " | ".join(headers) + " |"
    bar = "|" + "|".join("---" if index == 0 else "---:" for index in range(len(headers))) + "|"
    body = ["| " + " | ".join(row) + " |" for row in rows]
    return "\n".join([head, bar, *body])


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    stage("check main unchanged")
    if extract_main(SNAP / "v47_run_backtest.py") != extract_main(V47_PATH):
        raise SystemExit("ABORT main() changed")

    stage("load prices")
    calendar, panel, benchmark_prices, no_trade, price_audit = base.load_prices(v47.DATA_END)
    signal_days = base.month_end_sessions(calendar, v47.DATA_END)
    membership, membership_audit = base.load_memberships(signal_days)
    stage("load cik")
    cik_map, map_audit = base.load_cik_map(signal_days)
    share_rows = {}
    stage("load sec")
    fcf_values, shares_values, sec_audit = v47.load_point_in_time_fcf_and_shares(
        cik_map, signal_days, share_rows
    )
    symbols = list(panel.columns)
    stage("load close")
    close_panel, close_audit = v47.load_split_adjusted_closes(calendar, symbols, no_trade)
    split_suffix, split_conflicts = v47.load_split_suffix()
    real_quote, last_quote, quote_info = build_quote_mask(panel, calendar, no_trade)
    symbol_index = {symbol: index for index, symbol in enumerate(symbols)}
    calendar_index = {day: index for index, day in enumerate(calendar)}

    mismatches = 0
    for index, ((day, cik), shares) in enumerate(shares_values.items()):
        if index >= 300:
            break
        got = v47.shares_asof(share_rows[cik], day)
        if got is None or float(got["value"]) != float(shares["value"]) or got["end"] != shares["end"]:
            mismatches += 1
    if mismatches:
        raise SystemExit(f"ABORT_MISMATCH shares {mismatches}")

    stage("build original")
    targets_original, daily_original = v47.build_fcf_targets(
        calendar, signal_days, panel, close_panel, membership, cik_map, fcf_values,
        share_rows, split_suffix, fix_a=False, fix_c=False,
    )
    stage("build A")
    targets_a, daily_a = v47.build_fcf_targets(
        calendar, signal_days, panel, close_panel, membership, cik_map, fcf_values,
        share_rows, split_suffix, fix_a=True, fix_c=False,
    )
    stage("build C")
    targets_c, daily_c = v47.build_fcf_targets(
        calendar, signal_days, panel, close_panel, membership, cik_map, fcf_values,
        share_rows, split_suffix, fix_a=True, fix_c=True,
    )

    stage("simulate original")
    nav_base, audit_base = base.simulate(calendar, panel, targets_original, 5)
    nav_ledger, audit_ledger, holdings, trades = v47.simulate_with_ledger(
        calendar, panel, targets_original, 5
    )
    if float((nav_base - nav_ledger).abs().max()) > 1e-8:
        raise SystemExit("ABORT_MISMATCH ledger nav")
    saved = json.loads((SNAP / "result.json").read_text(encoding="utf-8"))
    saved_block = saved["results"]["5bp"]["fcf_yield_only"]
    saved_audit = saved["simulation_audits"]["5bp"]["fcf_yield_only"]
    original_metrics = metrics_of(nav_base)
    assert_close("cagr_2011", original_metrics["2011-2020"]["cagr"],
                 saved_block["development_2011_2020"]["strategy"]["cagr"], 1e-8)
    assert_close("sharpe_2011", original_metrics["2011-2020"]["sharpe"],
                 saved_block["development_2011_2020"]["strategy"]["sharpe"], 1e-6)
    assert_close("dd_2011", original_metrics["2011-2020"]["max_drawdown"],
                 saved_block["development_2011_2020"]["strategy"]["max_drawdown"], 1e-8)
    assert_close("cagr_2021", original_metrics["2021-2024"]["cagr"],
                 saved_block["previously_exposed_2021_2024"]["strategy"]["cagr"], 1e-8)
    assert_close("turnover", audit_base["total_two_way_turnover_fraction"],
                 saved_audit["total_two_way_turnover_fraction"], 1e-6)
    if audit_base["first_invested_session"] != saved_audit["first_invested_session"]:
        raise SystemExit("ABORT_MISMATCH first invested")
    spy_nav = base.benchmark_nav(benchmark_prices)["SPY"]
    spy_metrics = metrics_of(spy_nav)
    assert_close("spy_2011", spy_metrics["2011-2020"]["cagr"],
                 saved_block["development_2011_2020"]["aligned_vs_SPY"]["benchmark"]["cagr"], 1e-8)

    write_nav(SNAP / "original_nav.csv", nav_base)
    write_holdings(SNAP / "original_holdings.csv", holdings)
    write_trades(SNAP / "original_trades.csv", trades)
    stage("original ledger saved")

    stage("simulate A")
    nav_a, _ = base.simulate(calendar, panel, targets_a, 5)
    stage("simulate A+B")
    nav_ab, audit_ab = fixed_sim(
        calendar, panel, targets_a, real_quote, last_quote,
        commission_bps=DECISION_COMMISSION_BPS, slippage_bps=DECISION_SLIPPAGE_BPS,
        weight_cap=v47.WEIGHT_CAP, delist_return=PRIMARY_DELIST_RETURN,
    )
    stage("simulate A+B+C")
    nav_abc, audit_abc = fixed_sim(
        calendar, panel, targets_c, real_quote, last_quote,
        commission_bps=DECISION_COMMISSION_BPS, slippage_bps=DECISION_SLIPPAGE_BPS,
        weight_cap=v47.WEIGHT_CAP, delist_return=PRIMARY_DELIST_RETURN, record=True,
    )
    adopted = metrics_of(nav_abc)
    stepwise = {
        "原始": metrics_of(nav_base),
        "+A": metrics_of(nav_a),
        "+A+B": metrics_of(nav_ab),
        "+A+B+C": adopted,
    }

    stage("delist sensitivity")
    sensitivity = {}
    for label, rate in (("0%", 0.0), ("-30%", -0.30), ("-100%", -1.0)):
        if rate == PRIMARY_DELIST_RETURN:
            sensitivity[label] = adopted
            continue
        nav, _ = fixed_sim(
            calendar, panel, targets_c, real_quote, last_quote,
            commission_bps=DECISION_COMMISSION_BPS, slippage_bps=0.0,
            weight_cap=v47.WEIGHT_CAP, delist_return=rate,
        )
        sensitivity[label] = metrics_of(nav)

    stage("costs")
    cost_rows = []
    gross_nav, gross_audit = fixed_sim(
        calendar, panel, targets_c, real_quote, last_quote,
        commission_bps=0.0, slippage_bps=0.0, weight_cap=v47.WEIGHT_CAP,
        delist_return=PRIMARY_DELIST_RETURN,
    )
    gross_metrics = metrics_of(gross_nav)
    cost_runs = [("0+0", 0.0, 0.0, gross_metrics, gross_audit),
                 ("5+0", 5.0, 0.0, adopted, audit_abc)]
    for slippage in (5.0, 10.0, 20.0):
        nav, audit = fixed_sim(
            calendar, panel, targets_c, real_quote, last_quote,
            commission_bps=5.0, slippage_bps=slippage, weight_cap=v47.WEIGHT_CAP,
            delist_return=PRIMARY_DELIST_RETURN,
        )
        cost_runs.append((f"5+{int(slippage)}", 5.0, slippage, metrics_of(nav), audit))
    for label, commission, slippage, metric, audit in cost_runs:
        cost_rows.append({
            "label": label, "commission_bps": commission, "slippage_bps": slippage,
            "metrics": metric, "full_cagr": metric["全期"]["cagr"],
            "full_sharpe": metric["全期"]["sharpe"],
            "turnover": audit.get("annual_two_way_turnover"),
            "holding_calendar_days": audit.get("average_closed_holding_calendar_days"),
            "holding_trading_days": audit.get("average_closed_holding_trading_days"),
        })

    stage("delay and parameters")
    nav_delay, _ = fixed_sim(
        calendar, panel, targets_c, real_quote, last_quote,
        commission_bps=5.0, slippage_bps=0.0, weight_cap=v47.WEIGHT_CAP,
        delist_return=PRIMARY_DELIST_RETURN, execute_lag=2,
    )
    delay_metrics = metrics_of(nav_delay)
    robust_rows = [{"name": "基线 50只 / 1.99%", "cagr": adopted["全期"]["cagr"],
                    "sharpe": adopted["全期"]["sharpe"], "max_drawdown": adopted["全期"]["max_drawdown"]}]
    variants = [
        ("持仓 40", dict(positions=40)),
        ("持仓 60", dict(positions=60)),
        ("上限 1.592%", dict(weight_cap=v47.WEIGHT_CAP * 0.8)),
        ("上限 2.388%", dict(weight_cap=v47.WEIGHT_CAP * 1.2)),
        ("历史 192", dict(min_history=192)),
        ("历史 288", dict(min_history=288)),
        ("缺口 5", dict(max_gap=5)),
        ("缺口 7", dict(max_gap=7)),
        ("股数 144日", dict(max_share_age=144)),
        ("股数 216日", dict(max_share_age=216)),
    ]
    for name, overrides in variants:
        stage(f"robust {name}")
        weight_cap = overrides.get("weight_cap", v47.WEIGHT_CAP)
        build_args = {
            "positions": overrides.get("positions", v47.POSITIONS),
            "min_history": overrides.get("min_history", v47.MIN_HISTORY),
            "max_gap": overrides.get("max_gap", v47.MAX_GAP),
            "max_share_age": overrides.get("max_share_age", v47.MAX_SHARE_AGE_DAYS),
        }
        if "weight_cap" in overrides and len(overrides) == 1:
            targets = targets_c
        else:
            targets, _ = v47.build_fcf_targets(
                calendar, signal_days, panel, close_panel, membership, cik_map, fcf_values,
                share_rows, split_suffix, fix_a=True, fix_c=True, **build_args,
            )
        nav, _ = fixed_sim(
            calendar, panel, targets, real_quote, last_quote,
            commission_bps=5.0, slippage_bps=0.0, weight_cap=weight_cap,
            delist_return=PRIMARY_DELIST_RETURN,
        )
        metric = metrics_of(nav)["全期"]
        robust_rows.append({"name": name, "cagr": metric.get("cagr"), "sharpe": metric.get("sharpe"),
                            "max_drawdown": metric.get("max_drawdown"), "months": len(targets)})

    stage("shuffle")
    rng = np.random.default_rng(SHUFFLE_SEED)
    shuffle_sharpes = []
    shuffle_cagrs = []
    for draw in range(SHUFFLE_N):
        if draw % 50 == 0:
            stage(f"shuffle {draw}")
        shuffled = {}
        for row in daily_c:
            names = list(row["yields"])
            if len(names) < v47.POSITIONS:
                continue
            pick = rng.choice(len(names), size=v47.POSITIONS, replace=False)
            shuffled[row["day"]] = sorted(names[int(index)] for index in pick)
        nav, _ = fixed_sim(
            calendar, panel, shuffled, real_quote, last_quote,
            commission_bps=5.0, slippage_bps=0.0, weight_cap=v47.WEIGHT_CAP,
            delist_return=PRIMARY_DELIST_RETURN,
        )
        metric = metrics_of(nav)["全期"]
        shuffle_sharpes.append(metric.get("sharpe"))
        shuffle_cagrs.append(metric.get("cagr"))
    real_sharpe = adopted["全期"]["sharpe"]
    finite_sharpes = np.array([value for value in shuffle_sharpes if value is not None], dtype=float)
    beats = int(np.sum(finite_sharpes >= real_sharpe))
    shuffle = {
        "n": SHUFFLE_N, "finite": int(len(finite_sharpes)), "real": real_sharpe,
        "p95": float(np.quantile(finite_sharpes, 0.95)),
        "p05": float(np.quantile(finite_sharpes, 0.05)),
        "median": float(np.median(finite_sharpes)),
        "max": float(finite_sharpes.max()),
        "p": (1 + beats) / (SHUFFLE_N + 1),
        "sharpes": finite_sharpes,
        "cagr_median": float(np.nanmedian(np.array(shuffle_cagrs, dtype=float))),
    }

    stage("diagnostics")
    _bias_table_clean.calendar_index = calendar_index
    bias = _bias_table_clean(daily_original, daily_a, panel.to_numpy(dtype=float),
                             real_quote, last_quote, symbol_index)
    spots = spot_checks(calendar, close_panel, share_rows, cik_map, split_suffix)
    extremes = extreme_held_days(calendar, panel, close_panel, audit_abc["trades"], real_quote, split_suffix)
    extreme_count = market_extreme_count(panel, real_quote)
    adopted_daily = daily_returns(nav_abc, date(2011, 1, 1), date(2024, 12, 31))
    spy_daily = daily_returns(spy_nav, date(2011, 1, 1), date(2024, 12, 31))
    bootstrap = block_bootstrap(adopted_daily, spy_daily)
    french = load_french()
    strategy_reg = regress(monthly_returns(nav_abc) - 0, french) if french is not None else None
    if french is not None and strategy_reg is not None:
        strategy_month = monthly_returns(nav_abc)
        spy_month = monthly_returns(spy_nav)
        rf = french.copy()
        rf["month"] = rf["month"].astype(int)
        def excess_series(month_returns):
            frame = month_returns.copy()
            frame.index = frame.index.year * 100 + frame.index.month
            joined = frame.rename("r").to_frame().join(rf.set_index("month")["rf"], how="inner")
            out = joined["r"] - joined["rf"]
            out.index = pd.to_datetime(out.index.astype(str), format="%Y%m") + pd.offsets.MonthEnd(0)
            return out
        strategy_reg = regress(excess_series(strategy_month), french)
        spy_reg = regress(excess_series(spy_month), french)
    else:
        spy_reg = None

    history = walk_historical_sharpes()
    dsr = deflated_sharpe(adopted_daily, history["sharpes"], history["cells"]) if len(history["sharpes"]) else None
    yahoo = fetch_yahoo()
    member_names = set()
    for names in membership.values():
        member_names |= set(names)
    missing_members = sorted(member_names - set(symbols))

    write_nav(OUT / "adopted_nav.csv", nav_abc)
    write_holdings(OUT / "adopted_holdings.csv", audit_abc["holdings"])
    write_trades(OUT / "adopted_trades.csv", audit_abc["trades"])
    with (OUT / "delist_events.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=["ticker", "date", "last_quote", "weight", "assumed_return"])
        writer.writeheader()
        writer.writerows(audit_abc["delist_event_rows"])
    with (REPORT_DIR / "audit_v47_fixed_extreme_days.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=[
            "ticker", "date", "prev_adj", "adj", "adj_return", "prev_close", "close",
            "split_ratio", "unadjusted_split", "real_event",
        ])
        writer.writeheader()
        for row in extremes:
            writer.writerow(row)

    strategy_years = year_rows(nav_abc)
    spy_years = year_rows(spy_nav)
    year_table = []
    for left, right in zip(strategy_years, spy_years):
        year_table.append({
            "year": left["year"],
            "strategy": left.get("total_return"),
            "strategy_dd": left.get("max_drawdown"),
            "spy": right.get("total_return"),
            "spy_dd": right.get("max_drawdown"),
            "excess": None if left.get("total_return") is None or right.get("total_return") is None
            else left["total_return"] - right["total_return"],
        })
    drop1 = best_years(strategy_years, 1)
    drop2 = best_years(strategy_years, 2)
    spy_drop1 = best_years(spy_years, 1)
    spy_drop2 = best_years(spy_years, 2)
    drop_stats = {
        "strategy_drop1": cagr_excluding(strategy_years, set(drop1)),
        "strategy_drop2": cagr_excluding(strategy_years, set(drop2)),
        "spy_own_drop1": cagr_excluding(spy_years, set(spy_drop1)),
        "spy_own_drop2": cagr_excluding(spy_years, set(spy_drop2)),
        "spy_same_drop1": cagr_excluding(spy_years, set(drop1)),
        "spy_same_drop2": cagr_excluding(spy_years, set(drop2)),
    }

    sensitive = False
    base_cagr = adopted["全期"]["cagr"]
    base_sharpe = adopted["全期"]["sharpe"]
    for row in robust_rows[1:]:
        cagr_bad = row["cagr"] is None or (base_cagr is not None and row["cagr"] < base_cagr - ROBUST_CAGR_DROP)
        sharpe_bad = row["sharpe"] is None or (base_sharpe is not None and row["sharpe"] < base_sharpe - ROBUST_SHARPE_DROP)
        row["sensitive"] = bool(cagr_bad or sharpe_bad)
        sensitive = sensitive or row["sensitive"]
    delay_drop = None
    if adopted["全期"]["cagr"] is not None and delay_metrics["全期"]["cagr"] is not None:
        delay_drop = adopted["全期"]["cagr"] - delay_metrics["全期"]["cagr"]
    unadjusted_held = [row for row in extremes if row["unadjusted_split"]]

    yahoo_metrics = yahoo if yahoo is not None else {
        name: {"cagr": YAHOO_20261104[name]["cagr"], "vol": YAHOO_20261104[name]["vol"],
               "sharpe": YAHOO_20261104[name]["sharpe"], "max_drawdown": YAHOO_20261104[name]["max_drawdown"],
               "calmar": None}
        for name in PERIODS
    }
    yahoo_gap = abs((spy_metrics["全期"].get("cagr") or 0) - (yahoo_metrics["全期"].get("cagr") or 0))
    verdicts = {
        "SPY含分红基准对比": ("通过" if yahoo_gap <= 0.0002 else "存疑",
                          "本地 SPY adj_close 与 Yahoo 含分红价格的全期年化差不超过 0.02 个百分点。"
                          if yahoo_gap <= 0.0002 else
                          f"本地与 Yahoo 全期年化差为 {yahoo_gap * 100:.4f} 个百分点。"),
        "成本敏感性": ("通过", "手续费和滑点分开记账。判定用的扣费结果是每边手续费 5 bps、滑点 0，与冻结研究的每边 5 bps 相同。税没有计入。"),
        "分年度表现": ("通过", "2011 到 2024 每个自然年都有收益、回撤和相对 SPY 的差额，并给了去掉最好年份后的年化。"),
        "未来函数": ("失败" if delay_drop is not None and delay_drop > DELAY_FAIL_CAGR_DROP else "存疑",
                    "选股不再读取 t+1 报价。退市分类仍要看样本后段是否再也没有报价，这只进入收益记账，不进入选股。"
                    + (f" 信号再延后一天，全期年化变化 {delay_drop * 100:.2f} 个百分点。" if delay_drop is not None else "")),
        "随机打乱": ("通过" if shuffle["p"] < 0.05 and real_sharpe > shuffle["p95"] else "失败",
                    f"p={shuffle['p']:.4f}，真实夏普 {num(real_sharpe)}，打乱 95 分位 {num(shuffle['p95'])}。"),
        "参数稳健性": ("存疑" if sensitive else "通过",
                     "事先规则：任一 ±20% 情景的全期年化比基线低超过 5 个百分点，或夏普低超过 0.25，就标参数敏感。不从情景里挑参数。"
                     + (" 本次触发了这个规则。" if sensitive else " 本次没有触发。")),
        "数据质量": ("失败" if unadjusted_held else "存疑",
                    "持仓期内仍有未调整进复权价的拆股。" if unadjusted_held else
                    "退市原因和收购对价不在数据里。主结果按事先规定把原因无法判断的终端缺报价记为 -30%，没有另选更好看的假设。"),
    }

    alpha_t = None if strategy_reg is None else strategy_reg["alpha_t"]
    sharpe_ok = (adopted["全期"]["sharpe"] or -999) > (spy_metrics["全期"]["sharpe"] or 999) and (
        (adopted["全期"]["cagr"] or -999) - (spy_metrics["全期"]["cagr"] or 0) >= 0.02)
    dd_ok = abs(adopted["全期"]["max_drawdown"] or -999) <= 1.5 * abs(spy_metrics["全期"]["max_drawdown"] or 1)
    shuffle_ok = shuffle["p"] < 0.05
    alpha_ok = alpha_t is not None and alpha_t >= 2
    audit_ok = all(item[0] != "失败" for item in verdicts.values())
    enter = sharpe_ok and dd_ok and shuffle_ok and alpha_ok and audit_ok

    payload = {
        "stepwise": {name: {period: {k: item.get(k) for k in ("cagr", "vol", "sharpe", "max_drawdown", "calmar")}
                            for period, item in metric.items()} for name, metric in stepwise.items()},
        "adopted_audit": {key: value for key, value in audit_abc.items()
                          if key not in {"holdings", "trades", "delist_event_rows"}},
        "ab_audit": {key: value for key, value in audit_ab.items()
                     if key not in {"holdings", "trades", "delist_event_rows"}},
        "sensitivity_cagr": {name: item["全期"]["cagr"] for name, item in sensitivity.items()},
        "cost_rows": [{k: v for k, v in row.items() if k != "metrics"} | {
            "cagr": {period: row["metrics"][period]["cagr"] for period in PERIODS},
            "sharpe": {period: row["metrics"][period]["sharpe"] for period in PERIODS},
        } for row in cost_rows],
        "shuffle": {k: v for k, v in shuffle.items() if k != "sharpes"},
        "bootstrap": {k: v for k, v in bootstrap.items() if k != "diffs"},
        "spots": spots,
        "bias": bias,
        "verdicts": verdicts,
        "enter": enter,
        "quote_info": quote_info,
        "split_conflicts": len(split_conflicts),
        "missing_member_tickers": len(missing_members),
        "extreme_market_days": extreme_count,
        "extreme_held_days": len(extremes),
        "unadjusted_held": len(unadjusted_held),
    }
    (OUT / "summary.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")

    lines = V47_PATH.read_text(encoding="utf-8").splitlines()
    def line_of(token: str) -> str:
        for index, line in enumerate(lines, start=1):
            if token in line:
                return str(index)
        return "?"

    tag = "v47-original"
    report = []
    report.append("# V47 fcf_yield_only 缺陷修复审计")
    report.append("")
    report.append("这是 V47 `fcf_yield_only` 的 bug 修复版，不是新策略。选股仍然是信号日点时自由现金流收益率最高的 50 只，单股上限 1.99%，只做多，不加杠杆，月末信号、下一交易日调仓。没有重新训练，没有调参，也没有按结果改规则。")
    report.append("")
    report.append(f"最终采用的是 **+A+B+C**。原始、+A、+A+B 只用于对照。四档里哪一档更高，都不改变采用的版本。")
    report.append("")
    report.append("## 1. 版本说明与修复清单")
    report.append("")
    report.append(f"工作区根目录 `F:\\AI Quant` 不是 git 仓库。标签 `{tag}` 打在 `research/experiments/v47_fcf_yield_momentum/snapshot_v47_original`，指向修复前的 V47 脚本、它导入的 V43 脚本，以及当时的 `result.json`。修复前 `main()` 的源码与快照一致。")
    report.append("")
    report.append("原始逐日净值、持仓和成交由这份未修改逻辑重放得到，分别是快照目录里的 `original_nav.csv`、`original_holdings.csv`、`original_trades.csv`。重放的 2011—2020 年化、夏普、回撤、2021—2024 年化和双边换手与冻结的 `result.json` 一致。标签没有改指向这些新文件。")
    report.append("")
    report.append("`v43` 的 `simulate()` 没有改。修复后的记账在 V47 文件的新函数里。`main()` 里的原始循环没有改，默认跑法仍是旧结果。")
    report.append("")
    report.append("| 开关 | 位置 | 做了什么 |")
    report.append("|---|---|---|")
    report.append(f"| A | `build_fcf_targets`，约第 {line_of('# FIX_A')} 行 | 候选资格改为信号日 t 有报价。不再因为 `observed[index + 1]` 没有报价就把股票从排序里删掉。 |")
    report.append(f"| B | `simulate_fixed`，约第 {line_of('def simulate_fixed')} 行 | 缺报价不再前向填充。连续缺报价超过 10 个交易日且之后再无报价，在第 11 个缺失交易日记退市收益并变成现金。 |")
    report.append(f"| C | `build_fcf_targets`，约第 {line_of('# FIX_C')} 行 | 市值改为后复权收盘价 × 申报股数 × 申报期末之后的拆股乘积，使价格和股数同一口径。 |")
    report.append("")
    report.append("事先定死、没有按结果修改的口径：")
    report.append("")
    report.append("- 判定用的扣费结果是每边手续费 5 bps、滑点 0。这与冻结研究里每边合计 5 bps 相同，只是把这一笔记成手续费。滑点 5、10、20 bps 是加在这 5 bps 之上的敏感性，不替换判定结果。")
    report.append("- 数据里没有并购对价，也没有破产或退市原因代码。主结果把每一个终端缺报价都视为原因无法判断，收益按 -30%。0% 和 -100% 只做对照，不选其中更好看的。")
    report.append("- 临时缺口沿用最近一笔真实成交价，下一次真实报价时一次计入整段涨跌。这在算术上和旧的“缺口日记 0、复牌日补涨跌”相同。旧方法的问题是退市后的仓位永远留在组合里继续记 0。新方法在确认退市后把仓位变成现金。")
    report.append("- 选中但当天买不到的股票不把名额摊给其他股票，空出名额保持现金。已经持有、当天卖不掉的股票继续留在组合里，直到能卖出或被记为退市。")
    report.append("- 价格来源 `carried-patch` 视为预先填充，不当成真实报价。")
    report.append("- 税不计入。")
    report.append("")
    report.append("## 2. 逐步修复对比")
    report.append("")
    headers = ["版本"]
    for name in PERIODS:
        headers.extend([f"{name}年化", f"{name}波动", f"{name}夏普", f"{name}回撤", f"{name}卡玛"])
    report.append(markdown_table(headers, [
        render_metric_row(name, metric).strip("| ").split(" | ")
        for name, metric in stepwise.items()
    ]))
    report.append("")
    report.append("采用行是 +A+B+C。")
    report.append("")
    report.append("### 退市假设")
    report.append("")
    report.append(markdown_table(
        ["未知原因退市收益", "全期年化", "相对 -30% 的年化差"],
        [[name, pct(item["全期"]["cagr"]), pct((item["全期"]["cagr"] or 0) - (sensitivity["-30%"]["全期"]["cagr"] or 0))]
         for name, item in sensitivity.items()],
    ))
    report.append("")
    report.append(f"修复后持仓缺报价 {audit_abc['missing_quote_stock_days']} 个股票日，其中临时缺口 {audit_abc['temporary_gap_stock_days']}，终端缺口 {audit_abc['terminal_gap_stock_days']}。退市事件 {audit_abc['delist_events']} 笔。事件清单在 `fixed_outputs/delist_events.csv`。")
    report.append("")
    report.append("### 市值抽查")
    report.append("")
    report.append("对照市值只用来看数量级，不参与计算，也没有拿来改公式。价格档案里的 `close` 已经是后复权价，所以修复不是把股数再乘一遍已经体现在价格里的拆股，而是乘上申报期末之后的拆股，把后复权价还原回申报股数的口径。")
    report.append("")
    report.append(markdown_table(
        ["代码", "日期", "股数截止", "收盘价", "拆股因子", "修复前市值", "修复后市值", "对照数量级", "数量级"],
        [[row["ticker"], row["session"] or "—", row["share_end"] or "—",
          "—" if row["close"] is None else f"{row['close']:.4f}",
          "—" if row["split_factor_after_share_end"] is None else f"{row['split_factor_after_share_end']:.4g}",
          "—" if row["old_cap"] is None else f"{row['old_cap']/1e9:.1f}B",
          "—" if row["new_cap"] is None else f"{row['new_cap']/1e9:.1f}B",
          f"{row['reference_cap']/1e9:.0f}B",
          "合理" if row["magnitude_ok"] else ("无股数" if row["new_cap"] is None else "偏离")]
         for row in spots],
    ))
    report.append("")
    report.append("![净值](audit_v47_fixed_收益.png)")
    report.append("")
    report.append("## 3. 七项自查")
    report.append("")
    report.append("判定用的是 +A+B+C、每边手续费 5 bps、滑点 0、未知退市 -30%。")
    report.append("")
    report.append("### 3.1 SPY 含分红基准")
    report.append("")
    report.append(markdown_table(
        ["区间", "策略年化", "策略波动", "策略夏普", "策略回撤", "策略卡玛", "SPY年化", "SPY波动", "SPY夏普", "SPY回撤", "SPY卡玛"],
        [[name, pct(adopted[name]["cagr"]), pct(adopted[name]["vol"]), num(adopted[name]["sharpe"]),
          pct(adopted[name]["max_drawdown"]), num(adopted[name]["calmar"]),
          pct(spy_metrics[name]["cagr"]), pct(spy_metrics[name]["vol"]), num(spy_metrics[name]["sharpe"]),
          pct(spy_metrics[name]["max_drawdown"]), num(spy_metrics[name]["calmar"])]
         for name in PERIODS],
    ))
    report.append("")
    source = "本次重新拉取的 Yahoo Finance SPY adjclose" if yahoo is not None else "2026-11-04 已拉取、本次重拉失败后沿用的 Yahoo Finance SPY adjclose"
    report.append(f"基准来源：{source}。本地全期年化 {pct(spy_metrics['全期']['cagr'])}，Yahoo 全期年化 {pct(yahoo_metrics['全期'].get('cagr'))}。")
    report.append("")
    report.append("### 3.2 成本")
    report.append("")
    report.append("税不计入。年换手率是双边换手（买卖权重变化绝对值之和）除以建仓日至样本末日的年数。平均持仓天数是已清仓回合的日历天数，交易日数写在后面。")
    report.append("")
    report.append(markdown_table(
        ["手续费 bps", "滑点 bps", "2011-2020年化", "2021-2024年化", "全期年化", "全期夏普", "双边年换手", "平均持仓日历日", "平均持仓交易日"],
        [[str(int(row["commission_bps"])), str(int(row["slippage_bps"])),
          pct(row["metrics"]["2011-2020"]["cagr"]), pct(row["metrics"]["2021-2024"]["cagr"]),
          pct(row["full_cagr"]), num(row["full_sharpe"]), num(row["turnover"], 2),
          num(row["holding_calendar_days"], 1), num(row["holding_trading_days"], 1)]
         for row in cost_rows],
    ))
    report.append("")
    report.append("![成本](audit_v47_fixed_成本.png)")
    report.append("")
    commission_drag = (gross_metrics["全期"]["cagr"] or 0) - (adopted["全期"]["cagr"] or 0)
    report.append(f"手续费从 0 到 5 bps、滑点保持 0，全期年化下降 {pct(commission_drag)}。")
    for row in cost_rows:
        if row["slippage_bps"] <= 0:
            continue
        drag = (adopted["全期"]["cagr"] or 0) - (row["full_cagr"] or 0)
        report.append(f"在手续费 5 bps 之上再加滑点 {int(row['slippage_bps'])} bps，全期年化再下降 {pct(drag)}。")
    report.append("")
    report.append("### 3.3 分年度")
    report.append("")
    report.append(markdown_table(
        ["年", "策略收益", "策略回撤", "SPY收益", "SPY回撤", "收益差"],
        [[str(row["year"]), pct(row["strategy"]), pct(row["strategy_dd"]), pct(row["spy"]),
          pct(row["spy_dd"]), pct(row["excess"])] for row in year_table],
    ))
    report.append("")
    report.append(f"去掉策略收益最高的 {drop1[0]} 年后，策略年化 {pct(drop_stats['strategy_drop1']['cagr'])}，同一年从 SPY 去掉后 SPY 年化 {pct(drop_stats['spy_same_drop1']['cagr'])}。")
    report.append(f"去掉策略收益最高的两年 {drop2[0]}、{drop2[1]} 后，策略年化 {pct(drop_stats['strategy_drop2']['cagr'])}，同一组年份从 SPY 去掉后 SPY 年化 {pct(drop_stats['spy_same_drop2']['cagr'])}。")
    report.append(f"若按 SPY 自己的最好年份去掉，去掉 {spy_drop1[0]} 后 SPY 年化 {pct(drop_stats['spy_own_drop1']['cagr'])}；去掉 {spy_drop2[0]}、{spy_drop2[1]} 后 SPY 年化 {pct(drop_stats['spy_own_drop2']['cagr'])}。")
    report.append("去掉年份后的年化，是剩余自然年收益连乘后再按剩余年数开方，不是把空出来的年份当成零收益留在原长度里。")
    report.append("")
    report.append("![年度](audit_v47_fixed_年度.png)")
    report.append("")
    report.append("### 3.4 未来函数")
    report.append("")
    report.append("| 输入 | 时间依据 | 是否进入 fcf_yield_only 排序 |")
    report.append("|---|---|---|")
    report.append("| 历史标普 500 成分 | 信号日 t 落在成员区间内 | 是 |")
    report.append("| 复权价历史、240 日有效报价、最大缺口 6 日 | 只用 t 及更早的价格 | 是，作为资格过滤，不作为排序分数 |")
    report.append("| 信号日复权价 | t 当日报价。修复后用它代替 t+1 报价存在性 | 是 |")
    report.append("| t+1 报价是否存在 | 信号日还不知道 | 否。这是被去掉的过滤 |")
    report.append("| 自由现金流 | SEC 申报 `filed < t` 且报告期 `end <= t` 的 TTM | 是 |")
    report.append("| 普通股股数 | `filed < t`、`end <= t`、报告期末距 t 不超过 180 日 | 是 |")
    report.append("| 市值用的收盘价 | t 当日后复权收盘价 | 是 |")
    report.append("| 拆股因子 | 只乘申报期末到 t 之间、以及为了把后复权价还原成当时价格所需要的拆股。后复权价里的未来拆股与还原因子对消，不改变 t 日可知的市值 | 是 |")
    report.append("| 12 减 1 月动量 | t 及更早的复权价 | 否。冻结策略不按动量排序 |")
    report.append("| 下一月收益标签 | 信号日之后的价格 | 否。只在其他研究模型的 IC 里使用，本次冻结策略不读 |")
    report.append("| 退市确认 | 需要看到之后再无报价 | 否。只在持仓收益记账时使用 |")
    report.append("")
    report.append("基本面是 point-in-time：申报日必须早于信号日。")
    report.append("")
    report.append(f"原来的执行已经是信号日的下一交易日。再延后一天后，全期年化 {pct(delay_metrics['全期']['cagr'])}，夏普 {num(delay_metrics['全期']['sharpe'])}，相对采用版本的年化变化 {pct(0 if delay_drop is None else -delay_drop)}。")
    report.append("")
    report.append("### 3.5 随机打乱")
    report.append("")
    report.append(f"每个信号月在当日合格股票里随机抽 50 只，抽 {SHUFFLE_N} 次，种子 {SHUFFLE_SEED}。p = (1 + 打乱夏普不低于真实夏普的次数) / {SHUFFLE_N + 1}。")
    report.append("")
    report.append(markdown_table(
        ["指标", "5分位", "中位数", "95分位", "最大", "真实策略", "p值"],
        [["夏普", num(shuffle["p05"]), num(shuffle["median"]), num(shuffle["p95"]),
          num(shuffle["max"]), num(real_sharpe), f"{shuffle['p']:.4f}"]],
    ))
    report.append("")
    report.append("![打乱](audit_v47_fixed_打乱.png)")
    report.append("")
    report.append("### 3.6 参数 ±20%")
    report.append("")
    report.append("持仓数、单股上限、最短历史、最大缺口、股数新鲜度各自上下 20%。缺口 6 的 20% 不是整数，四舍五入成 5 和 7。最短历史的 +20% 是 288，而资格窗口只有 253 个交易日，因此没有任何股票能通过，这一行会变成空仓。这是观察，不把参数改回做得到的数。")
    report.append("")
    report.append(markdown_table(
        ["情景", "全期年化", "全期夏普", "全期回撤", "相对基线年化", "相对基线夏普", "标记"],
        [[row["name"], pct(row["cagr"]), num(row["sharpe"]), pct(row["max_drawdown"]),
          "—" if row["name"].startswith("基线") or row["cagr"] is None or base_cagr is None else pct(row["cagr"] - base_cagr),
          "—" if row["name"].startswith("基线") or row["sharpe"] is None or base_sharpe is None else num(row["sharpe"] - base_sharpe),
          "" if row["name"].startswith("基线") else ("参数敏感" if row["sensitive"] else "")]
         for row in robust_rows],
    ))
    report.append("")
    report.append("![稳健性](audit_v47_fixed_稳健.png)")
    report.append("")
    report.append("### 3.7 数据质量")
    report.append("")
    report.append(f"- 成员区间 {membership_audit['interval_rows']} 行，唯一代码 {membership_audit['unique_interval_tickers']}。价格列 {len(symbols)} 个。成员代码里有 {len(missing_members)} 个不在价格列中。")
    report.append(f"- 真实报价 {quote_info['real_quotes']} 行，非交易日屏蔽 {quote_info['no_trade_rows']} 行，`carried-patch` {quote_info['carried_patch_rows']} 行。拆股比率冲突 {len(split_conflicts)} 条。")
    report.append(f"- 全市场价格相邻交易日涨跌超过 50% 的股票日：{extreme_count}。冻结持仓期内：{len(extremes)}。其中被拆股比例解释、因而复权价没有调好的：{len(unadjusted_held)}。")
    report.append(f"- 回报使用 `adj_close`，其中含拆股和分红。市值使用 `close` 和申报股数，并按修复 C 对齐。分红没有在市值上再加一次。")
    report.append(f"- SEC：映射 CIK {sec_audit['mapped_ciks']}，找到档案 {sec_audit['companyfacts_files_found']}，有历史股数的 CIK {sec_audit['ciks_with_historical_shares']}。")
    report.append("")
    report.append("### 结论表")
    report.append("")
    report.append(markdown_table(
        ["审计项", "结论", "原因"],
        [[name, item[0], item[1]] for name, item in verdicts.items()],
    ))
    report.append("")
    report.append("## 4. 只读诊断")
    report.append("")
    report.append("### D1. 原来的 t+1 报价过滤")
    report.append("")
    report.append("候选是修复 A 之后、在旧市值口径下能算出自由现金流收益率的股票。被剔除的是这些候选里没有 t+1 报价的股票。12 个月收益从信号日收盘算约 252 个交易日；若在这窗口内被认定为退市，则乘上 -30%。")
    report.append("")
    report.append(markdown_table(
        ["区间", "候选股票月", "剔除股票月", "占比", "剔除的不同代码", "剔除后12个月平均", "剔除收益样本", "留下的12个月平均", "留下收益样本", "因此新进前50的股票月", "被挤出前50的股票月"],
        [[name, str(item["candidates"]), str(item["dropped_count"]), pct(item["dropped_share"]),
          str(item["dropped_tickers"]), pct(item["dropped_mean_12m"]), str(item["dropped_return_n"]),
          pct(item["kept_mean_12m"]), str(item["kept_return_n"]),
          str(item["entered_top50"]), str(item["displaced_top50"])]
         for name, item in bias.items()],
    ))
    report.append("")
    report.append("原规则还会留下一批 t 日没有报价、但 t+1 有报价的股票。上表“原规则多留、修复后不留”的股票月数量是：")
    report.append("")
    report.append("，".join(f"{name} {item['original_only_no_t_quote']}" for name, item in bias.items()) + "。")
    report.append("")
    report.append("### D2. 13.5% 和 18.7% 对不上 18.44% 的原因")
    report.append("")
    report.append(f"冻结 V47 `fcf_yield_only`、每边 5 bps 的分段年化是：2011—2020 为 {pct(original_metrics['2011-2020']['cagr'])}，2021—2024 为 {pct(original_metrics['2021-2024']['cagr'])}。同一条净值从 2010-12-31 连到 2024-12-31，全期年化是 {pct(original_metrics['全期']['cagr'])}。两段总收益连乘后与全期总收益是同一条路径，所以 18.03% 和 19.48% 合在一起就是约 18.44%，这里没有另一套口径。")
    report.append("")
    report.append(f"同期 SPY 是 {pct(spy_metrics['2011-2020']['cagr'])} 和 {pct(spy_metrics['2021-2024']['cagr'])}。其中 2021—2024 的 {pct(spy_metrics['2021-2024']['cagr'])} 保留一位小数就是 13.5%。它是基准，不是策略分段。")
    report.append("")
    report.append("18.7% 不是这两段里的任何一段。冻结结果里，QQQ 在 2011—2014 折的年化是 18.77%，保留一位小数是 18.8%，不是策略年化。上一份只读审计里，把单股上限调到 2.388% 的观察行全期年化是 18.72%，保留一位小数是 18.7%。那是一次参数观察，不是 2011—2020 或 2021—2024 的分段，也没有被采用。")
    report.append("")
    report.append("把 13.5% 放 10 年、18.7% 放 4 年再合成，得到的年化大约是 14.9%，本来就不会等于 18.44%。这组数字对不上，是因为它们不是 V47 冻结策略的两个分段。")
    report.append("")
    hits_135 = history["rounded_hits"]["13.5"]
    hits_187 = history["rounded_hits"]["18.7"]
    report.append(f"在已保存、且小于 20MB 的结果文件里，策略单元格年化保留一位小数后等于 13.5% 的例子有 {len(hits_135)} 条已列出，等于 18.7% 的有 {len(hits_187)} 条已列出。它们来自不同路径，不是同一个 V47 全期结果的两个分段。")
    if hits_135 or hits_187:
        report.append("")
        report.append(markdown_table(
            ["显示", "文件", "年化", "起点", "终点"],
            [[shown, f"{hit['path']} {hit['trail']}", pct(hit["cagr"]), str(hit["start"]), str(hit["end"])]
             for shown, hits in (("13.5%", hits_135), ("18.7%", hits_187)) for hit in hits[:8]],
        ))
    report.append("")
    report.append("### D3. 试验次数与 Deflated Sharpe")
    report.append("")
    report.append("N 的定义事先写成：`research` 和 `reports` 里小于 20MB 的 JSON 中，每个不含 `fold`、不含基准对照的策略绩效单元格算一次试验。同一策略的分段折和 `aligned_vs_SPY` 里的重复数字不重复计。本次的打乱、±20% 和滑点网格是规定好的观察，不计入 N。夏普方差是这些单元格年化夏普除以 sqrt(252) 之后的样本方差。DSR 使用 Bailey and López de Prado (2014)，日频夏普，T 为采用版本 2011—2024 的日收益个数。偏度和峰度是这些日收益的样本矩，峰度用原始峰度而不是超额峰度。")
    report.append("")
    report.append(f"版本目录和 Lean 策略文件共 {len(strategy_directories())} 个名字。计入 N 的绩效单元格 {history['cells']} 个。超过 20MB 因而没有展开的文件 {len(history['skipped_large_files'])} 个，这些文件没有被编造成夏普。")
    report.append("")
    if dsr:
        report.append(markdown_table(
            ["项", "值"],
            [["N", str(dsr["N"])],
             ["日频夏普方差", num(dsr["variance_daily_sharpe"], 6)],
             ["SR*", num(dsr["sr_star"], 4)],
             ["样本日频夏普", num(dsr["sr_daily"], 4)],
             ["T", str(dsr["T"])],
             ["偏度", num(dsr["skew"], 3)],
             ["原始峰度", num(dsr["raw_kurtosis"], 3)],
             ["DSR", num(dsr["dsr"], 4)]],
        ))
        report.append("")
        report.append(dsr["note"])
    report.append("")
    report.append("各版本最长已存储窗口的夏普如下。很多文件没有单独的全样本夏普，表里是该版本已存储的最长窗口，不能当成同口径全样本。")
    report.append("")
    report.append(markdown_table(
        ["版本或文件", "单元格数", "最长窗口夏普", "年化", "起点", "终点"],
        [[row["version"], str(row["cells"]), num(row["sharpe"]), pct(row["cagr"]),
          str(row["start"]), str(row["end"])] for row in history["version_rows"]],
    ))
    report.append("")
    report.append("### D4. Fama-French 五因子加动量")
    report.append("")
    if strategy_reg is None:
        report.append("Ken French 月度数据这次没有拿到。回归没有做，下面的 t 值条件视为不满足。没有用估计值代替。")
    else:
        def reg_table(title, reg):
            return "\n".join([
                f"**{title}**，月份 {reg['n']}。年化 alpha {pct(reg['alpha_annualized'])}，alpha 的 t 值 {num(reg['alpha_t'], 2)}，R² {num(reg['r2'], 3)}。",
                "",
                markdown_table(
                    ["因子", "beta", "t"],
                    [[name, num(reg["betas"][name], 3), num(reg["tstats"][name], 2)] for name in reg["betas"]],
                ),
            ])
        report.append("超额收益是策略或 SPY 的月收益减去 French 无风险收益。alpha 年化是月 alpha 乘 12。t 值是普通最小二乘的经典标准误，不是 Newey-West。")
        report.append("")
        report.append(reg_table("策略", strategy_reg))
        report.append("")
        if spy_reg:
            report.append(reg_table("SPY", spy_reg))
        report.append("")
        if alpha_t is not None and alpha_t < 2:
            report.append("无显著 alpha，主要是因子暴露。")
    report.append("")
    report.append("### D5. 相对 SPY 的夏普差")
    report.append("")
    report.append(f"日收益块长 {BOOT_BLOCK} 个交易日，约 6 个月，有放回圆周块抽样 {bootstrap['draws']} 次，种子 {BOOT_SEED}。夏普与正文相同，是日均收益除以样本标准差再乘 sqrt(252)。")
    report.append("")
    report.append(f"样本差值 {num(bootstrap['point'])}。95% 区间 [{num(bootstrap['p2_5'])}, {num(bootstrap['p97_5'])}]。")
    report.append("")
    report.append("![bootstrap](audit_v47_fixed_bootstrap.png)")
    report.append("")
    report.append("### D6. 持仓期内单日涨跌超过 50%")
    report.append("")
    report.append("只计相邻两个都有真实报价的交易日，并且前一日收盘时策略持有该股票。退市假设造成的 -30% 或 -100% 不是报价，不记在这里。`real_event` 为否表示价格跳变能被当日记录的拆股比例解释，复权价没有把拆股去掉。为真只表示现有字段不能用拆股解释，不能据此证明它是新闻意义上的真实事件。")
    report.append("")
    if not extremes:
        report.append("没有这样的股票日。")
    else:
        report.append(markdown_table(
            ["代码", "日期", "前复权价", "后复权价", "涨跌", "前收盘", "后收盘", "拆股比", "未调整拆股", "不能用拆股解释"],
            [[row["ticker"], row["date"], f"{row['prev_adj']:.4f}", f"{row['adj']:.4f}", pct(row["adj_return"]),
              f"{row['prev_close']:.4f}", f"{row['close']:.4f}",
              "—" if row["split_ratio"] is None else f"{row['split_ratio']:.4g}",
              "是" if row["unadjusted_split"] else "否",
              "是" if row["real_event"] else "否"] for row in extremes],
        ))
    report.append("")
    report.append("同一张表也写在 `reports/audit_v47_fixed_extreme_days.csv`。")
    report.append("")
    report.append("### D7. 手续费和滑点各自侵蚀多少")
    report.append("")
    report.append(f"零成本全期年化 {pct(gross_metrics['全期']['cagr'])}。手续费 5 bps、滑点 0 的全期年化 {pct(adopted['全期']['cagr'])}。手续费侵蚀 {pct(commission_drag)}。")
    report.append("")
    report.append(markdown_table(
        ["滑点", "全期年化", "相对 5 bps 手续费、0 滑点的侵蚀"],
        [[f"{int(row['slippage_bps'])} bps", pct(row["full_cagr"]),
          pct((adopted["全期"]["cagr"] or 0) - (row["full_cagr"] or 0))]
         for row in cost_rows if row["commission_bps"] == 5],
    ))
    report.append("")
    report.append("税不计入。")
    report.append("")
    report.append("## 5. 对照事先写定的判定")
    report.append("")
    excess = None if adopted["全期"]["cagr"] is None or spy_metrics["全期"]["cagr"] is None else adopted["全期"]["cagr"] - spy_metrics["全期"]["cagr"]
    dd_ratio = None
    if adopted["全期"]["max_drawdown"] not in (None, 0) and spy_metrics["全期"]["max_drawdown"] not in (None, 0):
        dd_ratio = abs(adopted["全期"]["max_drawdown"]) / abs(spy_metrics["全期"]["max_drawdown"])
    checks = [
        ("全期扣费夏普高于 SPY，且年化超额至少 2 个百分点",
         "是" if sharpe_ok else "否",
         f"策略夏普 {num(adopted['全期']['sharpe'])}，SPY 夏普 {num(spy_metrics['全期']['sharpe'])}，年化超额 {pct(excess)}。"),
        ("最大回撤不超过 SPY 的 1.5 倍",
         "是" if dd_ok else "否",
         f"策略回撤 {pct(adopted['全期']['max_drawdown'])}，SPY 回撤 {pct(spy_metrics['全期']['max_drawdown'])}，倍数 {num(dd_ratio, 2)}。"),
        ("随机打乱 p < 0.05", "是" if shuffle_ok else "否", f"p={shuffle['p']:.4f}。"),
        ("FF alpha 的 t 值至少为 2",
         "是" if alpha_ok else "否",
         "没有回归结果。" if alpha_t is None else f"t={alpha_t:.2f}。" + ("" if alpha_ok else "无显著 alpha，主要是因子暴露。")),
        ("七项自查没有失败", "是" if audit_ok else "否",
         "、".join(name for name, item in verdicts.items() if item[0] == "失败") or "没有失败项。"),
    ]
    report.append(markdown_table(["条件", "是否满足", "结果"], [[a, b, c] for a, b, c in checks]))
    report.append("")
    if enter:
        report.append("五条事先写定的条件都满足。")
    else:
        reasons = "；".join(f"{name}：{detail}" for name, ok, detail in checks if ok == "否")
        report.append(f"不进入模拟盘。原因：{reasons}")
        if alpha_t is not None and alpha_t < 2:
            report.append("")
            report.append("无显著 alpha，主要是因子暴露。")
    report.append("")
    report.append("本次没有把这个结果接入模拟盘任务、控制台或 Lean。")
    report.append("")
    save_charts(nav_base, nav_abc, spy_nav, cost_rows, year_table, shuffle, robust_rows, bootstrap)
    REPORT.write_text("\n".join(report), encoding="utf-8")
    stage("REPORT_WRITTEN")
    print("REPORT_WRITTEN", flush=True)


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception:
        traceback.print_exc()
        raise
