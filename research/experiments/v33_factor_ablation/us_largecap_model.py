"""本地只做多的美股模型评估与模拟信号。"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import sys
import zipfile
from collections import deque
from bisect import bisect_right
from datetime import date, datetime, timezone
from pathlib import Path

import numpy as np
import joblib
from sklearn.ensemble import HistGradientBoostingRegressor
from universe import SEMICONDUCTOR_WATCHLIST

ROOT = Path(__file__).resolve().parents[3]
DATA_ROOT = ROOT / "Lean" / "Data" / "equity" / "usa"
MAX_DATA_DATE = date(2023, 12, 31)
LEGACY_SCHWAB_DAILY = ROOT / "data_clean" / "pre2025" / "schwab" / "daily"
ALL_STOCKS_DAILY = ROOT / "data_clean" / "pre2025" / "schwab_all_stocks" / "daily"
ALL_STOCKS_LATEST_DAILY = ROOT / "data_clean" / "pre2025" / "schwab_all_stocks" / "latest_quotes.csv"
STOCK_UNIVERSE_PATH = ROOT / "data_clean" / "pre2025" / "schwab_all_stocks" / "current_stock_universe.csv"
SCHWAB_DAILY = ALL_STOCKS_DAILY if ALL_STOCKS_DAILY.is_dir() else LEGACY_SCHWAB_DAILY
PIT_FILE = ROOT / "research" / "data" / "pit_universe.csv"
RESULT_DIR = ROOT / "research" / "results"
SIGNAL_PATH = ROOT / "console" / "daily_logs" / "latest_model_signal.json"
MODEL_NAME = "美股个股横截面梯度提升"
MODEL_VERSION = "US-LC-2.7"
AI_CANDIDATE_VERSION = "AI-QS-1.0"
MODEL_CACHE_PATH = ROOT / "data_clean" / "pre2025" / "schwab_all_stocks" / f"{MODEL_VERSION}_model.joblib"
BENCHMARK = "SPY"
EXCLUDED = {"BNO", "EEM", "IWM", "QQQ", "SHY", "SPY", "USO", "UW"}
FEATURE_DAYS = 60
MIN_TRAIN_DAYS = 504
REBALANCE_DAYS = 21
TRAINING_LOOKBACK_SESSIONS = 1260
TRAIN_SAMPLE_INTERVAL = 21
MIN_CROSS_SECTION = 50
TOP_K = 5
MAX_POSITION_WEIGHT = 0.20
TARGET_DAILY_RISK = 0.01
COST_BPS = (5, 10)
TARGET_CAGR = 0.50
TARGET_DRAWDOWN = None
TRAIN_CALENDAR: list[date] = []
TRAIN_CALENDAR_INDEX: dict[date, int] = {}
FROZEN_BACKTEST_PATH = RESULT_DIR / "robust_stock_backtest_20201101_20261030_schwab_clean_v3.json"


class ResearchError(RuntimeError):
    pass


def _factor_components(ticker: str) -> list[tuple[date, float, float]]:
    path = DATA_ROOT / "factor_files" / f"{ticker.lower()}.csv"
    if not path.exists():
        return []
    rows = []
    with path.open("r", encoding="utf-8") as handle:
        for line in handle:
            if not line.strip():
                continue
            try:
                factor_day = datetime.strptime(line[:8], "%Y%m%d").date()
            except ValueError:
                continue
            if factor_day > MAX_DATA_DATE:
                continue
            parts = line.split(",")
            try:
                rows.append((factor_day, float(parts[1]), float(parts[2])))
            except (IndexError, ValueError):
                continue
    return sorted(rows)


def _factor_components_on(rows: list[tuple[date, float, float]], day: date) -> tuple[float, float]:
    price_factor = split_factor = 1.0
    for factor_day, row_price, row_split in reversed(rows):
        if factor_day < day:
            break
        price_factor, split_factor = row_price, row_split
    return price_factor, split_factor


def _schwab_adjustment_mode() -> str:
    report_path = ROOT / "data_clean" / "pre2025" / "schwab" / "refresh.json"
    try:
        report = json.loads(report_path.read_text(encoding="utf-8"))
        return str((report.get("corporate_action_adjustment") or {}).get("mode") or "unknown")
    except (OSError, json.JSONDecodeError):
        return "unknown"


def _load_schwab_csv(path: Path, ticker: str, mode: str) -> list[dict]:
    rows = []
    factor_rows = _factor_components(ticker) if mode == "raw" else []
    with path.open("r", newline="", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            try:
                day = datetime.fromisoformat(row.get("date") or row["time"]).date()
            except (KeyError, TypeError, ValueError):
                continue
            if day > MAX_DATA_DATE:
                break
            try:
                values = [float(row[key]) for key in ("open", "high", "low", "close", "volume")]
            except (KeyError, TypeError, ValueError):
                continue
            if mode == "raw":
                _price_factor, split_factor = _factor_components_on(factor_rows, day)
                values[:4] = [value * split_factor for value in values[:4]]
                values[4] = values[4] / split_factor if split_factor > 0 else values[4]
            if values[3] > 0:
                rows.append({"date": day, "open": values[0], "high": values[1], "low": values[2],
                             "close": values[3], "volume": values[4], "source": "嘉信官方行情"})
    return rows


def _load_latest_quote_cache(mode: str) -> dict[str, dict[date, dict]]:
    result: dict[str, dict[date, dict]] = {}
    if not ALL_STOCKS_LATEST_DAILY.exists():
        return result
    try:
        with ALL_STOCKS_LATEST_DAILY.open("r", newline="", encoding="utf-8-sig") as handle:
            for row in csv.DictReader(handle):
                ticker = (row.get("ticker") or "").strip().upper()
                try:
                    day = date.fromisoformat(row["date"])
                except (KeyError, TypeError, ValueError):
                    continue
                if day > MAX_DATA_DATE:
                    continue
                try:
                    values = [float(row[key]) for key in ("open", "high", "low", "close", "volume")]
                except (KeyError, TypeError, ValueError):
                    continue
                if not ticker or values[3] <= 0:
                    continue
                if mode == "raw":
                    factors = _factor_components(ticker)
                    _price_factor, split_factor = _factor_components_on(factors, day)
                    values[:4] = [value * split_factor for value in values[:4]]
                    values[4] = values[4] / split_factor if split_factor > 0 else values[4]
                result.setdefault(ticker, {})[day] = {
                    "date": day, "open": values[0], "high": values[1], "low": values[2],
                    "close": values[3], "volume": values[4], "source": "嘉信官方行情",
                }
    except OSError:
        return {}
    return result


def _load_lean_zip(path: Path, ticker: str) -> list[dict]:
    rows = []
    try:
        with zipfile.ZipFile(path) as archive:
            names = [name for name in archive.namelist() if not name.endswith("/")]
            if not names:
                return []
            factors = _factor_components(ticker)
            with archive.open(names[0]) as source:
                with io.TextIOWrapper(source, encoding="utf-8", errors="replace") as text:
                    for line in text:
                        if not line.strip():
                            continue
                        try:
                            day = datetime.strptime(line[:8], "%Y%m%d").date()
                        except ValueError:
                            continue
                        if day > MAX_DATA_DATE:
                            continue
                        parts = line.strip().split(",")
                        try:
                            _price_factor, scale = _factor_components_on(factors, day)
                            values = [float(parts[index]) / 10000.0 * scale for index in range(1, 5)]
                            volume = float(parts[5]) / scale if scale > 0 else float(parts[5])
                        except (IndexError, ValueError):
                            continue
                        if values[3] > 0:
                            rows.append({"date": day, "open": values[0], "high": values[1], "low": values[2],
                                         "close": values[3], "volume": volume, "source": "本地 Lean 日线"})
    except (OSError, zipfile.BadZipFile):
        return []
    return rows


def load_market() -> tuple[dict[str, list[dict]], dict]:
    global TRAIN_CALENDAR, TRAIN_CALENDAR_INDEX
    expanded_cache = SCHWAB_DAILY.resolve() == ALL_STOCKS_DAILY.resolve()
    if expanded_cache:
        if not STOCK_UNIVERSE_PATH.exists():
            raise ResearchError("全市场嘉信行情缓存缺少代码映射文件")
        aliases = {}
        with STOCK_UNIVERSE_PATH.open("r", newline="", encoding="utf-8-sig") as handle:
            for row in csv.DictReader(handle):
                cache_key = (row.get("cache_key") or "").strip().upper()
                symbol = (row.get("symbol") or "").strip().upper()
                if cache_key and symbol:
                    aliases[cache_key] = symbol
        adjustment_mode = _schwab_adjustment_mode()
        if adjustment_mode not in {"raw", "split_adjusted", "total_return_adjusted"}:
            raise ResearchError("嘉信日线复权口径未通过重叠数据校验")
        market = {}
        latest_quotes = _load_latest_quote_cache(adjustment_mode)
        source_counts = {"嘉信官方行情": 0, "本地 Lean 日线": 0}
        for path in SCHWAB_DAILY.glob("*.csv"):
            symbol = aliases.get(path.stem.upper(), path.stem.upper())
            if symbol in EXCLUDED:
                continue
            rows = _load_schwab_csv(path, symbol, adjustment_mode)
            by_date = {row["date"]: row for row in rows}
            by_date.update(latest_quotes.get(symbol, {}))
            rows = [by_date[day] for day in sorted(by_date)]
            if len(rows) < FEATURE_DAYS + 2:
                continue
            market[symbol] = rows
            source_counts["嘉信官方行情"] += len(rows)
        for benchmark in ("SPY", "QQQ"):
            path = SCHWAB_DAILY / f"{benchmark.lower()}.csv"
            if path.exists():
                rows = _load_schwab_csv(path, benchmark, adjustment_mode)
                by_date = {row["date"]: row for row in rows}
                by_date.update(latest_quotes.get(benchmark, {}))
                rows = [by_date[day] for day in sorted(by_date)]
                if rows:
                    market[benchmark] = rows
                    source_counts["嘉信官方行情"] += len(rows)
        if "SPY" not in market or "QQQ" not in market:
            raise ResearchError("全市场嘉信缓存缺少 SPY 或 QQQ 基准")
        TRAIN_CALENDAR = [row["date"] for row in market["SPY"]]
        TRAIN_CALENDAR_INDEX = {day: index for index, day in enumerate(TRAIN_CALENDAR)}
        return market, source_counts

    files = {path.stem.upper(): path for path in (DATA_ROOT / "daily").glob("*.zip")}
    symbols = sorted((set(files) | {path.stem.upper() for path in SCHWAB_DAILY.glob("*.csv")}) - EXCLUDED)
    market = {}
    source_counts = {"嘉信官方行情": 0, "本地 Lean 日线": 0}
    adjustment_mode = _schwab_adjustment_mode()
    for symbol in symbols:
        rows: dict[date, dict] = {}
        local_path = files.get(symbol)
        if local_path:
            rows.update({row["date"]: row for row in _load_lean_zip(local_path, symbol)})
        schwab_path = SCHWAB_DAILY / f"{symbol.lower()}.csv"
        if schwab_path.exists() and adjustment_mode in {"raw", "split_adjusted", "total_return_adjusted"}:
            rows.update({row["date"]: row for row in _load_schwab_csv(schwab_path, symbol, adjustment_mode)})
        clean = [rows[day] for day in sorted(rows)]
        if len(clean) < FEATURE_DAYS + 2:
            continue
        market[symbol] = clean
        for row in clean:
            source_counts[row["source"]] = source_counts.get(row["source"], 0) + 1
    for benchmark in ("SPY", "QQQ"):
        benchmark_rows: dict[date, dict] = {}
        if files.get(benchmark):
            benchmark_rows.update(
                {row["date"]: row for row in _load_lean_zip(files[benchmark], benchmark)}
            )
        benchmark_path = SCHWAB_DAILY / f"{benchmark.lower()}.csv"
        if benchmark_path.exists() and adjustment_mode in {"raw", "split_adjusted", "total_return_adjusted"}:
            benchmark_rows.update(
                {row["date"]: row for row in _load_schwab_csv(benchmark_path, benchmark, adjustment_mode)}
            )
        if benchmark_rows:
            market[benchmark] = [benchmark_rows[day] for day in sorted(benchmark_rows)]
            for row in market[benchmark]:
                source_counts[row["source"]] = source_counts.get(row["source"], 0) + 1
    if not market or BENCHMARK not in market:
        raise ResearchError("没有可用的日线或 SPY 基准数据")
    TRAIN_CALENDAR = [row["date"] for row in market[BENCHMARK]]
    TRAIN_CALENDAR_INDEX = {day: index for index, day in enumerate(TRAIN_CALENDAR)}
    return market, source_counts


def make_features(rows: list[dict], calendar: list[date] | None = None) -> tuple[dict[date, np.ndarray], dict[date, tuple[float, date]]]:
    by_day = {row["date"]: row for row in rows}
    days = calendar or sorted(by_day)
    closes = np.full(len(days), np.nan, dtype=float)
    volumes = np.full(len(days), np.nan, dtype=float)
    present = np.zeros(len(days), dtype=bool)
    calendar_index = {day: index for index, day in enumerate(days)}
    for day, row in by_day.items():
        index = calendar_index.get(day)
        if index is None:
            continue
        closes[index] = float(row["close"])
        volumes[index] = float(row["volume"])
        present[index] = True
    adjacent = present[1:] & present[:-1] & (closes[:-1] > 0)
    ratios = np.ones(len(days) - 1, dtype=float)
    np.divide(closes[1:], closes[:-1], out=ratios, where=adjacent)
    quarantined = np.flatnonzero(adjacent & (ratios > 11.0)) + 1
    present[quarantined] = False
    missing_prefix = np.concatenate(([0], np.cumsum(~present, dtype=np.int64)))
    features = {}
    labels = {}
    for i in range(FEATURE_DAYS, len(days)):
        if not present[i] or missing_prefix[i + 1] - missing_prefix[i - FEATURE_DAYS] != 0:
            continue
        price = closes[i]
        ret20 = closes[i - 19 : i + 1] / closes[i - 20 : i] - 1.0
        vol = float(np.std(ret20, ddof=1))
        volume_mean = float(np.mean(volumes[i - 19 : i + 1]))
        values = np.asarray(
            [
                price / closes[i - 1] - 1.0,
                price / closes[i - 5] - 1.0,
                price / closes[i - 20] - 1.0,
                price / closes[i - 60] - 1.0,
                price / np.mean(closes[i - 19 : i + 1]) - 1.0,
                price / np.mean(closes[i - 59 : i + 1]) - 1.0,
                vol,
                float(np.std(ret20[-5:], ddof=1)),
                0.0 if volume_mean <= 0 else volumes[i] / volume_mean - 1.0,
                float(np.max(closes[i - 19 : i + 1]) / price - 1.0),
            ],
            dtype=np.float32,
        )
        if np.isfinite(values).all():
            features[days[i]] = values
            label_end = i + REBALANCE_DAYS
            if (i % TRAIN_SAMPLE_INTERVAL == 0 and label_end < len(days) and
                    missing_prefix[label_end + 1] - missing_prefix[i] == 0):
                labels[days[i]] = (
                    closes[label_end] / price - 1.0,
                    days[label_end],
                )
    return features, labels


def _load_pit() -> tuple[list[date], dict[date, set[str]]]:
    if not PIT_FILE.exists():
        return [], {}
    snapshots: dict[date, set[str]] = {}
    with PIT_FILE.open("r", newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames or not {"date", "ticker"}.issubset(reader.fieldnames):
            return [], {}
        for row in reader:
            try:
                day = date.fromisoformat(row["date"].strip())
            except (AttributeError, KeyError, ValueError):
                continue
            if day > MAX_DATA_DATE:
                continue
            try:
                symbol = row["ticker"].strip().upper()
            except AttributeError:
                continue
            if symbol:
                snapshots.setdefault(day, set()).add(symbol)
    days = sorted(snapshots)
    return days, snapshots


def _members_on(day: date, pit_days: list[date], snapshots: dict[date, set[str]]) -> set[str] | None:
    index = bisect_right(pit_days, day) - 1
    if index < 0 or (day - pit_days[index]).days > 45:
        return None
    return snapshots[pit_days[index]]


def _training_rows(panels: dict, asof: date, pit_days: list[date], snapshots: dict) -> tuple[np.ndarray, np.ndarray]:
    asof_index = TRAIN_CALENDAR_INDEX.get(asof)
    if asof_index is None:
        raise ResearchError("训练日期不在嘉信 SPY 交易日历中")
    first_index = max(0, asof_index - TRAINING_LOOKBACK_SESSIONS)
    by_day: dict[date, list[tuple[np.ndarray, float]]] = {}
    for ticker, panel in panels.items():
        for day in panel["training_days"]:
            day_index = TRAIN_CALENDAR_INDEX[day]
            if day_index < first_index or day_index >= asof_index:
                continue
            values = panel["features"].get(day)
            label = panel["labels"].get(day)
            if values is None or label is None or label[1] > asof:
                continue
            members = _members_on(day, pit_days, snapshots)
            if members is not None and ticker not in members:
                continue
            by_day.setdefault(day, []).append((values, label[0]))
    xs, ys = [], []
    for observations in by_day.values():
        if len(observations) < MIN_CROSS_SECTION:
            continue
        raw = np.asarray([item[1] for item in observations], dtype=float)
        order = np.argsort(raw, kind="mergesort")
        sorted_returns = raw[order]
        sorted_ranks = np.empty(len(raw), dtype=float)
        start = 0
        while start < len(raw):
            end = start + 1
            while end < len(raw) and sorted_returns[end] == sorted_returns[start]:
                end += 1
            rank = ((start + end - 1) / 2 + 0.5) / len(raw) - 0.5
            sorted_ranks[start:end] = rank
            start = end
        ranks = np.empty(len(raw), dtype=float)
        ranks[order] = sorted_ranks
        xs.extend(item[0] for item in observations)
        ys.extend(ranks.tolist())
    if len(xs) < 500:
        raise ResearchError("历史样本不足 500 条，无法训练固定基线")
    return np.asarray(xs, dtype=float), np.asarray(ys, dtype=float)


def _fit_model(train_x: np.ndarray, train_y: np.ndarray) -> HistGradientBoostingRegressor:
    model = HistGradientBoostingRegressor(
        loss="squared_error",
        learning_rate=0.05,
        max_iter=100,
        max_depth=3,
        min_samples_leaf=50,
        l2_regularization=1.0,
        random_state=0,
    )
    model.fit(train_x, train_y)
    return model


def _weights_for(model, panels: dict, day: date, pit_days: list[date], snapshots: dict) -> tuple[dict[str, float], list[dict], list[dict]]:
    members = _members_on(day, pit_days, snapshots)
    candidates = []
    for ticker, panel in panels.items():
        if members is not None and ticker not in members:
            continue
        values = panel["features"].get(day)
        if values is None:
            continue
        predicted = float(model.predict(values.reshape(1, -1))[0])
        candidates.append((ticker, predicted, float(values[6])))
    candidates.sort(key=lambda item: item[1], reverse=True)
    selected = [row for row in candidates if row[1] > 0][:TOP_K]
    weights = {
        ticker: min(MAX_POSITION_WEIGHT, TARGET_DAILY_RISK / max(volatility, 0.005))
        for ticker, score, volatility in selected
    }
    positions = [
        {"ticker": ticker, "rank_score": score, "volatility_20d": volatility,
         "weight": weights[ticker]}
        for ticker, score, volatility in selected
    ]
    ranked = [{"ticker": ticker, "rank_score": score}
              for ticker, score, _volatility in candidates]
    return weights, positions, ranked


def _stats(days: list[date], returns: list[float], turnovers: list[float], costs_bps: int) -> dict:
    if not returns:
        return {"cagr": None, "max_drawdown": None, "sharpe": None, "turnover_annualized": 0.0}
    values = np.asarray(returns, dtype=float)
    equity = np.cumprod(1.0 + values)
    peaks = np.maximum.accumulate(np.maximum(1.0, equity))
    drawdowns = equity / peaks - 1.0
    years = max(0.0, (days[-1] - days[0]).days / 365.25)
    cagr = None if years <= 0 or equity[-1] <= 0 else float(equity[-1] ** (1.0 / years) - 1.0)
    deviation = float(np.std(values, ddof=1)) if len(values) > 1 else 0.0
    sharpe = None if deviation <= 0 else float(np.mean(values) / deviation * math.sqrt(252))
    total_turnover = float(sum(turnovers))
    return {
        "start": days[0].isoformat(),
        "end": days[-1].isoformat(),
        "days": len(values),
        "years": years,
        "cagr": cagr,
        "max_drawdown": float(np.min(drawdowns)),
        "sharpe": sharpe,
        "turnover_annualized": 0.0 if years <= 0 else total_turnover / years,
        "estimated_cost": total_turnover * costs_bps / 10000.0,
        "multiple": float(equity[-1]),
    }


def _minute_coverage() -> dict:
    root = DATA_ROOT / "minute"
    files = list(root.glob("*/*_trade.zip"))
    days = []
    symbols = set()
    for path in files:
        try:
            days.append(datetime.strptime(path.stem[:8], "%Y%m%d").date())
            symbols.add(path.parent.name.upper())
        except ValueError:
            continue
    schwab_files = list((ROOT / "data_clean" / "pre2025" / "schwab" / "minute").glob("*.csv"))
    official_rows = 0
    for path in schwab_files:
        try:
            with path.open("r", encoding="utf-8") as handle:
                official_rows += max(0, sum(1 for _ in handle) - 1)
            symbols.add(path.stem.upper())
        except OSError:
            pass
    return {
        "local_files": len(days),
        "local_symbols": sorted(symbols),
        "local_start": min(days).isoformat() if days else "",
        "local_end": max(days).isoformat() if days else "",
        "official_rows": official_rows,
        "official_symbols": [path.stem.upper() for path in schwab_files],
        "used_for_cost_calibration": False,
        "note": "分钟样本覆盖不完整，未用于推算交易费用；回测使用每边 5/10 基点假设。",
    }


def _data_fingerprint(market: dict, pit_file: Path = PIT_FILE) -> str:
    digest = hashlib.sha256(MODEL_VERSION.encode("ascii"))
    for ticker in sorted(market):
        digest.update(ticker.encode("ascii", errors="ignore"))
        for row in market[ticker]:
            digest.update(row["date"].isoformat().encode("ascii"))
            for key in ("open", "high", "low", "close", "volume"):
                digest.update(format(row[key], ".8f").encode("ascii"))
            digest.update(row["source"].encode("utf-8"))
    if pit_file.exists():
        digest.update(pit_file.read_bytes())
    return digest.hexdigest()[:12]


def _run_path(market: dict, panels: dict, calendar: list[date], pit_days: list[date], snapshots: dict) -> dict:
    count = len(calendar)
    train_end = int(count * 0.60)
    validation_end = int(count * 0.80)
    eval_start = max(MIN_TRAIN_DAYS, int(count * 0.40))
    if eval_start >= train_end or train_end >= validation_end or validation_end >= count - 1:
        raise ResearchError("历史区间不足以形成 60/20/20 的时间切分")

    daily_returns = {}
    for ticker, rows in market.items():
        series = {}
        for index in range(1, len(rows)):
            current_index = TRAIN_CALENDAR_INDEX.get(rows[index]["date"])
            previous_index = TRAIN_CALENDAR_INDEX.get(rows[index - 1]["date"])
            if current_index is not None and previous_index == current_index - 1:
                ratio = rows[index]["close"] / rows[index - 1]["close"]
                if ratio <= 11.0:
                    series[rows[index]["date"]] = ratio - 1.0
        daily_returns[ticker] = series
    weights: dict[str, float] = {}
    fit_model = None
    last_fit_index = -10_000
    target_rows = []
    daily = []
    missing_held_bars = 0
    for index in range(eval_start, count):
        day = calendar[index]
        gross_return = 0.0
        for ticker, weight in weights.items():
            row_return = daily_returns[ticker].get(day)
            if row_return is None:
                missing_held_bars += 1
                row_return = 0.0
            gross_return += weight * row_return

        turnover = 0.0
        if (index - eval_start) % REBALANCE_DAYS == 0:
            if fit_model is None or index - last_fit_index >= 63:
                train_x, train_y = _training_rows(panels, day, pit_days, snapshots)
                fit_model = _fit_model(train_x, train_y)
                last_fit_index = index
            new_weights, selected, _ranked = _weights_for(fit_model, panels, day, pit_days, snapshots)
            turnover = sum(abs(new_weights.get(ticker, 0.0) - weights.get(ticker, 0.0))
                           for ticker in set(new_weights) | set(weights))
            weights = new_weights
            target_rows.append({"date": day.isoformat(), "positions": selected,
                                "gross_exposure": round(sum(weights.values()), 6)})
        daily.append(
            {
                "date": day,
                "gross": gross_return,
                "net_5": (1.0 + gross_return) * (1.0 - turnover * 5 / 10000.0) - 1.0,
                "net_10": (1.0 + gross_return) * (1.0 - turnover * 10 / 10000.0) - 1.0,
                "spy": daily_returns.get(BENCHMARK, {}).get(day),
                "qqq": daily_returns.get("QQQ", {}).get(day),
                "turnover": turnover,
            }
        )
    segments = {
        "training_cv": (eval_start, train_end),
        "validation": (train_end, validation_end),
        "final_test": (validation_end, count),
    }
    result = {}
    for name, (begin, finish) in segments.items():
        selected = [row for row in daily if calendar[begin] <= row["date"] <= calendar[finish - 1]]
        if not selected:
            result[name] = {"metrics": {}, "stress_metrics": {}, "gross_metrics": {}, "spy": {}}
            continue
        dates = [row["date"] for row in selected]
        turnovers = [row["turnover"] for row in selected]
        metrics = {
            "metrics": _stats(dates, [row["net_5"] for row in selected], turnovers, 5),
            "stress_metrics": _stats(dates, [row["net_10"] for row in selected], turnovers, 10),
            "gross_metrics": _stats(dates, [row["gross"] for row in selected], [0.0] * len(selected), 0),
        }
        spy_returns = [row["spy"] for row in selected]
        qqq_returns = [row["qqq"] for row in selected]
        spy_stress = list(spy_returns)
        qqq_stress = list(qqq_returns)
        if spy_returns and all(value is not None for value in spy_returns):
            spy_returns[0] -= 5 / 10000.0
            spy_stress[0] -= 10 / 10000.0
        else:
            spy_returns = []
            spy_stress = []
        if qqq_returns and all(value is not None for value in qqq_returns):
            qqq_returns[0] -= 5 / 10000.0
            qqq_stress[0] -= 10 / 10000.0
        else:
            qqq_returns = []
            qqq_stress = []
        metrics["spy"] = _stats(dates, spy_returns, [0.0] * len(selected), 5)
        metrics["spy_stress"] = _stats(dates, spy_stress, [0.0] * len(selected), 10)
        metrics["qqq"] = _stats(dates, qqq_returns, [0.0] * len(selected), 5)
        metrics["qqq_stress"] = _stats(dates, qqq_stress, [0.0] * len(selected), 10)
        result[name] = metrics
    return {
        "training_window": [calendar[0].isoformat(), calendar[train_end - 1].isoformat()],
        "validation_window": [calendar[train_end].isoformat(), calendar[validation_end - 1].isoformat()],
        "final_window": [calendar[validation_end].isoformat(), calendar[-1].isoformat()],
        "segments": result,
        "rebalances": target_rows,
        "missing_held_bars": missing_held_bars,
    }


def _percentile_ranks(values: dict[str, float]) -> dict[str, float]:
    ordered = sorted(values.items(), key=lambda row: (-row[1], row[0]))
    denominator = max(1, len(ordered) - 1)
    return {ticker: 1.0 - index / denominator for index, (ticker, _value) in enumerate(ordered)}


def _combine_ai_candidates(model_scores: dict[str, float], momentum_6m: dict[str, float],
                           momentum_12_1: dict[str, float]) -> list[dict]:
    model_percentiles = _percentile_ranks(model_scores)
    six_month_percentiles = _percentile_ranks(momentum_6m)
    twelve_minus_one_percentiles = _percentile_ranks(momentum_12_1)
    rows = []
    for ticker in momentum_6m.keys() & momentum_12_1.keys():
        if model_scores[ticker] <= 0 and momentum_6m[ticker] <= 0 and momentum_12_1[ticker] <= 0:
            continue
        score = (
            0.50 * model_percentiles[ticker]
            + 0.25 * six_month_percentiles[ticker]
            + 0.25 * twelve_minus_one_percentiles[ticker]
        )
        rows.append({
            "ticker": ticker,
            "rank_score": round(score, 6),
            "model_rank_score": round(model_scores[ticker], 6),
            "momentum_6m": round(momentum_6m[ticker], 6),
            "momentum_12_1": round(momentum_12_1[ticker], 6),
        })
    rows.sort(key=lambda row: (-row["rank_score"], row["ticker"]))
    return rows[:25]


def _ai_candidate_pool(market: dict, calendar: list[date], day: date,
                       ranked: list[dict]) -> list[dict]:
    model_scores = {
        str(row.get("ticker") or ""): float(row["rank_score"])
        for row in ranked
        if row.get("ticker") and isinstance(row.get("rank_score"), (int, float))
    }
    day_index = TRAIN_CALENDAR_INDEX.get(day)
    if day_index is None or day_index < 252:
        return []
    window_days = calendar[day_index - 252:day_index + 1]
    window_start = window_days[0]
    momentum_6m = {}
    momentum_12_1 = {}
    for ticker in model_scores:
        rows = [
            row for row in (market.get(ticker) or [])
            if window_start <= row["date"] <= day
        ]
        closes = {row["date"]: float(row["close"]) for row in rows}
        if any(window_day not in closes for window_day in window_days):
            continue
        prices = [closes[window_day] for window_day in window_days]
        if any(not math.isfinite(price) or price <= 0 for price in prices):
            continue
        ratios = [right / left for left, right in zip(prices, prices[1:])]
        if any(ratio > 11.0 for ratio in ratios):
            continue
        momentum_6m[ticker] = prices[-1] / prices[-127] - 1.0
        momentum_12_1[ticker] = prices[-22] / prices[0] - 1.0

    return _combine_ai_candidates(model_scores, momentum_6m, momentum_12_1)


def _tail_prices(path: Path, end_day: date, count: int | None) -> list[tuple[date, float]]:
    rows = deque(maxlen=count)
    try:
        with path.open("r", newline="", encoding="utf-8-sig") as handle:
            for row in csv.DictReader(handle):
                try:
                    day = date.fromisoformat(row["date"])
                except (KeyError, TypeError, ValueError):
                    continue
                if day > min(end_day, MAX_DATA_DATE):
                    continue
                try:
                    close = float(row["close"])
                except (KeyError, TypeError, ValueError):
                    continue
                if close > 0 and math.isfinite(close):
                    rows.append((day, close))
    except OSError:
        return []
    return list(rows)


def _refresh_existing_signal_candidates() -> Path | None:
    try:
        signal = json.loads(SIGNAL_PATH.read_text(encoding="utf-8"))
        signal_day = date.fromisoformat(signal.get("as_of", ""))
        trained_day = date.fromisoformat(signal.get("model_trained_as_of", ""))
    except (OSError, json.JSONDecodeError, TypeError, ValueError):
        return None
    if (signal.get("model_version") != MODEL_VERSION
            or signal.get("ai_candidate_version") == AI_CANDIDATE_VERSION
            or not signal.get("candidates")):
        return None
    spy_history = _tail_prices(ALL_STOCKS_DAILY / "spy.csv", signal_day, None)
    spy_days = [day for day, _close in spy_history]
    if not spy_days or spy_days[-1] != signal_day:
        return None
    age = sum(trained_day < day <= signal_day for day in spy_days)
    if age >= 63 or len(spy_history) < 253:
        return None
    expected_days = spy_days[-253:]
    universe = {}
    try:
        with STOCK_UNIVERSE_PATH.open("r", newline="", encoding="utf-8-sig") as handle:
            universe = {
                row["symbol"].strip().upper(): row["cache_key"].strip().lower()
                for row in csv.DictReader(handle)
                if row.get("symbol") and row.get("cache_key")
            }
    except OSError:
        return None
    model_scores = {
        str(row.get("ticker") or ""): float(row["rank_score"])
        for row in signal["candidates"]
        if row.get("ticker") and isinstance(row.get("rank_score"), (int, float))
    }
    momentum_6m = {}
    momentum_12_1 = {}
    for ticker in model_scores:
        cache_key = universe.get(ticker)
        if not cache_key:
            continue
        recent = _tail_prices(ALL_STOCKS_DAILY / f"{cache_key}.csv", signal_day, 253)
        if len(recent) != 253 or [day for day, _close in recent] != expected_days:
            continue
        prices = [close for _day, close in recent]
        ratios = [right / left for left, right in zip(prices, prices[1:])]
        if any(ratio > 11.0 for ratio in ratios):
            continue
        momentum_6m[ticker] = prices[-1] / prices[-127] - 1.0
        momentum_12_1[ticker] = prices[-22] / prices[0] - 1.0
    signal["ai_candidate_version"] = AI_CANDIDATE_VERSION
    signal["ai_candidate_semantics"] = "本地模型排名与 6 个月、12 减 1 个月动量的综合横截面百分位；不是收益率预测"
    signal["ai_candidates"] = _combine_ai_candidates(model_scores, momentum_6m, momentum_12_1)
    SIGNAL_PATH.write_text(json.dumps(signal, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"沿用已冻结的模型排名；更新 AI 候选池 {len(signal['ai_candidates'])} 只，无重复训练。", flush=True)
    return SIGNAL_PATH


def _build_signal(market: dict, panels: dict, calendar: list[date], pit_days: list[date],
                  snapshots: dict, model, model_trained_as_of: date) -> dict:
    benchmark_day = calendar[-1]
    feature_days = sorted({day for panel in panels.values() for day in panel["features"] if day <= benchmark_day})
    recent_days = [day for day in feature_days if (benchmark_day - day).days <= 5]
    if not recent_days:
        raise ResearchError("股票池没有足够新鲜的最新日线特征；未生成股票或 DeepSeek 候选")
    asof = recent_days[-1]
    weights, positions, candidates = _weights_for(model, panels, asof, pit_days, snapshots)
    return {
        "model": MODEL_NAME,
        "model_version": MODEL_VERSION,
        "ai_candidate_version": AI_CANDIDATE_VERSION,
        "score_semantics": "21 个嘉信交易日个股前瞻收益的横截面排名分，范围约为 -0.5 至 0.5；不是收益率预测",
        "ai_candidate_semantics": "本地模型排名与 6 个月、12 减 1 个月动量的综合横截面百分位；不是收益率预测",
        "as_of": asof.isoformat(),
        "status": "只读模拟信号",
        "positions": positions,
        "candidates": candidates,
        "ai_candidates": _ai_candidate_pool(market, calendar, asof, candidates),
        "gross_exposure": round(sum(weights.values()), 6),
        "cash_weight": round(max(0.0, 1.0 - sum(weights.values())), 6),
        "rebalance_rule": f"每 {REBALANCE_DAYS} 个交易日评估",
        "model_trained_as_of": model_trained_as_of.isoformat(),
        "training_rule": f"每 63 个交易日滚动重训；每 {REBALANCE_DAYS} 个交易日更新排名；训练窗口 {TRAINING_LOOKBACK_SESSIONS} 个交易日",
        "risk_sizing": "模型排名用于选股，仓位按 20 日波动率反向缩放，并受 20% 单股上限约束；未投入资金保留现金",
        "universe_size": len(panels),
        "orders_sent": False,
    }


def _make_panels(market: dict) -> dict:
    panels = {}
    calendar = TRAIN_CALENDAR or [row["date"] for row in market[BENCHMARK]]
    for ticker, rows in market.items():
        if ticker in {BENCHMARK, "QQQ"} or len(rows) < MIN_TRAIN_DAYS + FEATURE_DAYS + REBALANCE_DAYS:
            continue
        features, labels = make_features(rows, calendar)
        if features:
            training_days = [
                day for day in features
                if day in labels and TRAIN_CALENDAR_INDEX.get(day, -1) % TRAIN_SAMPLE_INTERVAL == 0
            ]
            panels[ticker] = {
                "features": features,
                "labels": labels,
                "training_days": training_days,
            }
    if not panels:
        raise ResearchError("没有达到训练历史长度要求的个股")
    return panels


def _quality(market: dict, source_counts: dict, calendar: list[date], panels: dict,
             pit_days: list[date], snapshots: dict, run_path: dict) -> dict:
    rebalance_dates = [
        calendar[index]
        for index in range(max(MIN_TRAIN_DAYS, int(len(calendar) * 0.40)), len(calendar), REBALANCE_DAYS)
    ]
    covered = sum(_members_on(day, pit_days, snapshots) is not None for day in rebalance_dates)
    pit_coverage = covered / len(rebalance_dates) if rebalance_dates else 0.0
    pit_available = len(pit_days) >= 20 and pit_coverage >= 0.95
    total_bars = sum(source_counts.values())
    official_bars = source_counts.get("嘉信官方行情", 0)
    official_ratio = official_bars / total_bars if total_bars else 0.0
    latest = calendar[-1]
    age = (datetime.now(timezone.utc).date() - latest).days
    minute = _minute_coverage()
    calendar_index = {day: index for index, day in enumerate(calendar)}
    symbols_with_gaps = 0
    symbols_with_long_gaps = 0
    missing_sessions = 0
    for ticker, rows in market.items():
        if ticker in {BENCHMARK, "QQQ"}:
            continue
        indices = [calendar_index[row["date"]] for row in rows if row["date"] in calendar_index]
        gaps = [right - left - 1 for left, right in zip(indices, indices[1:]) if right - left > 1]
        if gaps:
            symbols_with_gaps += 1
            missing_sessions += sum(gaps)
        if any(gap >= REBALANCE_DAYS for gap in gaps):
            symbols_with_long_gaps += 1
    all_stock_cache = SCHWAB_DAILY.resolve() == ALL_STOCKS_DAILY.resolve()
    reasons = []
    if not pit_available:
        reasons.append("没有覆盖评估区间的历史时点大型股成分名单")
    if official_ratio < 0.95:
        reasons.append("历史日线主要来自本地数据，嘉信官方行情凭据或覆盖不足")
    adjustment_mode = _schwab_adjustment_mode()
    if adjustment_mode == "unknown":
        reasons.append("嘉信日线复权口径尚未通过本机历史重叠行情校验")
    if "QQQ" not in market:
        reasons.append("缺少 QQQ 同期基准行情")
    elif (run_path["segments"]["final_test"].get("qqq") or {}).get("cagr") is None:
        reasons.append("QQQ 最终留出区间缺少完整同期收益，无法完成基准比较")
    reasons.append("本地数据不含完整退市回报记录")
    if age > 7:
        reasons.append("最新日线已超过 7 个自然日")
    if run_path["missing_held_bars"]:
        reasons.append(f"持仓期间有 {run_path['missing_held_bars']} 个缺失日线观测")
    return {
        "grade": "可用于研究验证" if not reasons else "探索性研究",
        "research_grade": not reasons,
        "reasons": reasons,
        "daily_source_counts": source_counts,
        "official_bar_ratio": official_ratio,
        "latest_daily_date": latest.isoformat(),
        "daily_age_days": age,
        "schwab_adjustment_mode": adjustment_mode,
        "universe_source": "嘉信当前挂牌个股缓存；历史时点成分名单不可用" if all_stock_cache else "本机 Lean 与嘉信观察池",
        "return_basis": "嘉信日线抽样重叠数据指向拆股复权，但未逐代码验证；隔离超过 11 倍的单日上跳；不含股息总回报" if adjustment_mode == "split_adjusted" else adjustment_mode,
        "feature_continuity_rule": "只在 SPY 交易日历中存在完整 61 日回看行情和完整 21 日前瞻行情时生成样本；不跨缺失交易日拼接标签",
        "training_lookback_sessions": TRAINING_LOOKBACK_SESSIONS,
        "training_sample_interval_sessions": TRAIN_SAMPLE_INTERVAL,
        "training_sample_count": sum(len(panel["training_days"]) for panel in panels.values()),
        "symbols_with_missing_sessions": symbols_with_gaps,
        "symbols_with_gaps_of_at_least_21_sessions": symbols_with_long_gaps,
        "missing_sessions_between_available_bars": missing_sessions,
        "ticker_count": len(panels),
        "semiconductor_watchlist": list(SEMICONDUCTOR_WATCHLIST),
        "semiconductor_model_ready": sorted(set(panels).intersection(SEMICONDUCTOR_WATCHLIST)),
        "semiconductor_waiting_for_history": sorted(set(SEMICONDUCTOR_WATCHLIST) - set(panels)),
        "point_in_time_universe": pit_available,
        "universe_file": str(PIT_FILE) if PIT_FILE.exists() else "",
        "universe_snapshot_count": len(pit_days),
        "universe_snapshot_coverage": pit_coverage,
        "delisted_return_data": False,
        "minute": minute,
    }


def _existing_comparison() -> dict:
    path = ROOT / "research" / "walkforward_direction_result.json"
    if not path.exists():
        return {"available": False}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        metrics = data.get("net") or {}
    except (OSError, json.JSONDecodeError):
        return {"available": False}
    return {
        "available": True,
        "name": "既有日线梯度提升策略",
        "start": metrics.get("start"),
        "end": metrics.get("end"),
        "cagr": metrics.get("cagr"),
        "max_drawdown": metrics.get("max_drawdown"),
        "same_window": False,
        "note": "区间不同，仅作历史参照，不与本次留出区间直接排名。",
    }


def build_evaluation() -> dict:
    market, source_counts = load_market()
    calendar = sorted(row["date"] for row in market[BENCHMARK])
    panels = _make_panels(market)
    pit_days, snapshots = _load_pit()
    run_path = _run_path(market, panels, calendar, pit_days, snapshots)
    quality = _quality(market, source_counts, calendar, panels, pit_days, snapshots, run_path)
    final = run_path["segments"]["final_test"]
    metrics = final.get("metrics") or {}
    cagr = metrics.get("cagr")
    spy_cagr = (final.get("spy") or {}).get("cagr")
    qqq_cagr = (final.get("qqq") or {}).get("cagr")
    historical_gate = (
        cagr is not None and spy_cagr is not None and qqq_cagr is not None
        and cagr > TARGET_CAGR and cagr > spy_cagr and cagr > qqq_cagr
    )
    passed = False
    status = "未达标" if not historical_gate else "历史研究达到收益目标，等待 24 个月前瞻验收"
    fingerprint = _data_fingerprint(market)
    return {
        "model": MODEL_NAME,
        "model_version": MODEL_VERSION,
        "data_fingerprint": fingerprint,
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "status": status,
        "passed": passed,
        "metric_gate": bool(historical_gate),
        "target": {
            "cagr": TARGET_CAGR,
            "strictly_above": True,
            "beat_spy_and_qqq": True,
            "forward_months": 24,
            "max_drawdown_gate": False,
        },
        "parameters": {
            "learner": "HistGradientBoostingRegressor",
            "features": "1/5/20/60 个嘉信交易日动量、20/60 日均线偏离、20 日波动率、短期波动、成交量偏离、近 20 日回撤",
            "target": "21 个嘉信交易日后个股收益的同日横截面百分位排名；不是原始收益回归",
            "label_horizon_sessions": REBALANCE_DAYS,
            "training_lookback_sessions": TRAINING_LOOKBACK_SESSIONS,
            "training_sample_interval_sessions": TRAIN_SAMPLE_INTERVAL,
            "rebalance_days": REBALANCE_DAYS,
            "fit_every_days": 63,
            "top_k": TOP_K,
            "max_position_weight": MAX_POSITION_WEIGHT,
            "target_daily_risk_per_position": TARGET_DAILY_RISK,
            "max_gross_exposure": 1.0,
            "leverage": 1.0,
            "long_only": True,
            "cost_bps_each_way": list(COST_BPS),
        },
        "data_quality": quality,
        "split": {
            "scheme": "按时间顺序切分；训练交叉评估与验证窗口采用扩展窗口滚动；最终留出只评估一次",
            "training_window": run_path["training_window"],
            "training_cv_window": [
                run_path["segments"]["training_cv"]["metrics"].get("start"),
                run_path["segments"]["training_cv"]["metrics"].get("end"),
            ],
            "validation_window": run_path["validation_window"],
            "final_test_window": run_path["final_window"],
        },
        "training_cv": run_path["segments"]["training_cv"],
        "validation": run_path["segments"]["validation"],
        "final_test": {
            **final,
            "metric_gate": bool(historical_gate),
            "cagr_gap": None if cagr is None else cagr - TARGET_CAGR,
            "drawdown_headroom": None,
        },
        "existing_strategy": _existing_comparison(),
        "rebalances": run_path["rebalances"][-24:],
        "warnings": quality["reasons"],
    }


def _latest_result_path() -> Path | None:
    candidates = list(RESULT_DIR.glob(f"us_largecap_model_{MODEL_VERSION}_*.json"))
    return max(candidates, key=lambda path: path.stat().st_mtime_ns) if candidates else None


def latest_result() -> dict | None:
    path = _latest_result_path()
    if path is None:
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def evaluate() -> Path:
    if FROZEN_BACKTEST_PATH.exists():
        try:
            frozen = json.loads(FROZEN_BACKTEST_PATH.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            frozen = {}
        if frozen.get("model_version") == MODEL_VERSION:
            raise ResearchError("本模型版本的最终留出期已评估；请用新的前瞻数据验证，避免重复使用同一留出区间")
    RESULT_DIR.mkdir(parents=True, exist_ok=True)
    market, _source_counts = load_market()
    fingerprint = _data_fingerprint(market)
    path = RESULT_DIR / f"us_largecap_model_{MODEL_VERSION}_{fingerprint}.json"
    if path.exists():
        print(f"已存在同一模型与数据版本的结果，沿用原留出评估：{path.name}", flush=True)
        return path
    print("开始本地扩展窗口评估；此版本的最终留出区间只计算一次。", flush=True)
    result = build_evaluation()
    path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"状态：{result['status']}", flush=True)
    print(f"最终留出区间：{result['split']['final_test_window']}", flush=True)
    print(f"最终留出年化收益：{result['final_test']['metrics'].get('cagr')}", flush=True)
    print(f"最终留出最大回撤：{result['final_test']['metrics'].get('max_drawdown')}", flush=True)
    return path


def generate_signal() -> Path:
    refreshed = _refresh_existing_signal_candidates()
    if refreshed is not None:
        return refreshed
    market, _source_counts = load_market()
    calendar = sorted(row["date"] for row in market[BENCHMARK])
    panels = _make_panels(market)
    pit_days, snapshots = _load_pit()
    benchmark_day = calendar[-1]
    feature_days = sorted({day for panel in panels.values() for day in panel["features"] if day <= benchmark_day})
    recent_days = [day for day in feature_days if (benchmark_day - day).days <= 5]
    if not recent_days:
        raise ResearchError("股票池没有足够新鲜的最新日线特征；未生成股票或 DeepSeek 候选")
    asof = recent_days[-1]
    model = None
    model_trained_as_of = None
    try:
        cache = joblib.load(MODEL_CACHE_PATH)
        trained_as_of = date.fromisoformat(cache.get("trained_as_of", ""))
        age = calendar.index(asof) - calendar.index(trained_as_of)
        cached_model = cache.get("model")
        if (cache.get("model_version") == MODEL_VERSION and 0 <= age < 63
                and getattr(cached_model, "n_features_in_", None) == 10):
            model = cached_model
            model_trained_as_of = trained_as_of
    except (OSError, EOFError, ValueError, TypeError, AttributeError, KeyError, IndexError):
        pass
    if model is None:
        train_x, train_y = _training_rows(panels, asof, pit_days, snapshots)
        model = _fit_model(train_x, train_y)
        model_trained_as_of = asof
        resolved_cache = MODEL_CACHE_PATH.resolve()
        for banned in (ROOT / "data_clean", ROOT / "holdout"):
            base_dir = banned.resolve()
            if resolved_cache == base_dir or base_dir in resolved_cache.parents:
                raise ResearchError(f"封存样本拒绝写入: {resolved_cache}")
        MODEL_CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
        cache_tmp = MODEL_CACHE_PATH.with_suffix(".tmp")
        joblib.dump({"model_version": MODEL_VERSION, "trained_as_of": asof.isoformat(), "model": model}, cache_tmp)
        cache_tmp.replace(MODEL_CACHE_PATH)
    signal = _build_signal(market, panels, calendar, pit_days, snapshots, model, model_trained_as_of)
    SIGNAL_PATH.parent.mkdir(parents=True, exist_ok=True)
    SIGNAL_PATH.write_text(json.dumps(signal, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"信号日期：{signal['as_of']}；持仓数：{len(signal['positions'])}；总敞口：{signal['gross_exposure']:.0%}", flush=True)
    return SIGNAL_PATH


def main() -> int:
    try:
        if "--refresh-schwab" in sys.argv:
            from schwab_market_data import refresh

            report = refresh()
            print(f"嘉信日线更新代码数：{len(report['updated'])}；分钟线根数：{report['minute_bars']}", flush=True)
            if report["failures"]:
                print(f"失败代码数：{len(report['failures'])}", flush=True)
        elif "--signal" in sys.argv:
            generate_signal()
        else:
            evaluate()
        return 0
    except ResearchError as error:
        print(f"研究评估失败：{error}", flush=True)
        return 1
    except Exception as error:
        print(f"研究评估失败：{type(error).__name__}", flush=True)
        return 1


if __name__ == "__main__":
    sys.exit(main())
