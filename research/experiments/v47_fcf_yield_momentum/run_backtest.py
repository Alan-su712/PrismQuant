"""点时自由现金流收益率与动量的预注册消融回测。"""

from __future__ import annotations

import json
import math
import sys
import zipfile
from collections import defaultdict
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
V43_DIR = ROOT / "research" / "experiments" / "v43_pit_sp500_fundamental_momentum"
sys.path.append(str(ROOT / ".runtime" / "audit-venv" / "Lib" / "site-packages"))
sys.path.insert(0, str(V43_DIR))
import numpy as np
import pandas as pd

import run_backtest as base


EXPERIMENT = Path(__file__).resolve().parent
OUTPUT = EXPERIMENT / "result.json"
COMPANYFACTS = base.COMPANYFACTS
DATA_END = date(2024, 12, 31)
POSITIONS = 50
WEIGHT_CAP = 0.0199
MIN_HISTORY = 240
MAX_GAP = 6
MAX_SHARE_AGE_DAYS = 180
FEES_BPS = (5, 10)


def percentile(values: dict[str, float]) -> dict[str, float]:
    return base.rank(pd.Series(values, dtype=float)).to_dict() if values else {}


def correlation(left: list[float], right: list[float]) -> float | None:
    if len(left) < 50 or len(left) != len(right):
        return None
    value = float(np.corrcoef(left, right)[0, 1])
    return value if math.isfinite(value) else None


def dynamic_weights(history: list[dict]) -> tuple[float, float, dict]:
    recent = history[-36:]
    if len(recent) < 24:
        return 0.5, 0.5, {
            "ic_months": len(recent),
            "mean_fcf_yield_ic": None,
            "mean_momentum_ic": None,
        }
    fcf_mean = float(np.mean([row["fcf_yield_ic"] for row in recent]))
    momentum_mean = float(np.mean([row["momentum_ic"] for row in recent]))
    positive = [max(0.0, fcf_mean), max(0.0, momentum_mean)]
    total = sum(positive)
    normalized = [0.5, 0.5] if total <= 0 else [value / total for value in positive]
    weights = [0.25 + 0.5 * value for value in normalized]
    return weights[0], weights[1], {
        "ic_months": len(recent),
        "mean_fcf_yield_ic": fcf_mean,
        "mean_momentum_ic": momentum_mean,
    }


def load_split_adjusted_closes(calendar: list[date], symbols: list[str],
                               no_trade: set, max_date: date | None = None) -> tuple[pd.DataFrame, dict]:
    limit = base.SAMPLE_END if max_date is None else max_date
    if DATA_END > limit:
        raise ValueError(f"close window {DATA_END.isoformat()} is after {limit.isoformat()}")
    base.ensure_price_dataset(base.DATA_DIR, limit)
    connection = base.duckdb.connect()
    raw = connection.execute(
        """
        SELECT CAST(date AS DATE) AS day, upper(ticker) AS ticker, close
        FROM read_parquet(?)
        WHERE date >= ? AND date <= ? AND close > 0
        """,
        [str(base.DATA_DIR / "prices.parquet"), base.DATA_START.isoformat(), DATA_END.isoformat()],
    ).df()
    connection.close()
    raw["day"] = pd.to_datetime(raw["day"]).dt.date
    raw["ticker"] = raw["ticker"].map(base.normalize_symbol)
    duplicates = int(raw.duplicated(["day", "ticker"]).sum())
    if duplicates:
        raise ValueError(f"拆股调整收盘价存在重复证券日记录：{duplicates}")
    raw["actual_trade"] = [
        (symbol, day) not in no_trade
        for symbol, day in zip(raw["ticker"], raw["day"])
    ]
    raw.loc[~raw["actual_trade"], "close"] = np.nan
    panel = raw.pivot(index="day", columns="ticker", values="close")
    panel = panel.reindex(index=calendar, columns=symbols)
    return panel, {
        "rows": int(len(raw)),
        "symbols": int(raw["ticker"].nunique()),
        "duplicate_symbol_days": duplicates,
        "no_trade_rows_masked": int(raw["actual_trade"].eq(False).sum()),
        "price_field": "拆股调整收盘价；未使用分红调整收盘价计算市值",
    }


def share_observations(payload: dict) -> tuple[list[dict], str | None]:
    facts = payload.get("facts") or {}
    candidates = (
        ("dei", "EntityCommonStockSharesOutstanding"),
        ("us-gaap", "CommonStockSharesOutstanding"),
    )
    for namespace, tag in candidates:
        taxonomy = facts.get(namespace) or {}
        units = ((taxonomy.get(tag) or {}).get("units") or {})
        rows = []
        for unit in units:
            rows.extend(base.fundamentals._best_observations(taxonomy, (tag,), unit))
        rows = [
            row for row in rows
            if row["value"] > 0
            and row["filed"]
            and row["end"]
            and row["form"].startswith(("10-K", "10-Q", "20-F", "40-F"))
        ]
        if rows:
            return rows, f"{namespace}.{tag}"
    return [], None


def shares_asof(rows: list[dict], day: date, max_age: int | None = None) -> dict | None:
    limit = MAX_SHARE_AGE_DAYS if max_age is None else max_age
    available = [
        row for row in rows
        if row["filed"] < day
        and row["end"] <= day
        and (day - row["end"]).days <= limit
    ]
    if not available:
        return None
    return max(available, key=lambda row: (row["end"], row["filed"]))


def load_point_in_time_fcf_and_shares(cik_map: dict,
                                      signal_days: list[date],
                                      share_rows_out: dict | None = None,
                                      max_date: date | None = None) -> tuple[dict, dict, dict]:
    limit = base.SAMPLE_END if max_date is None else max_date
    if any(day > limit for day in signal_days):
        raise ValueError(f"companyfacts request extends after {limit.isoformat()}")
    days_by_cik = defaultdict(set)
    for (day, _symbol), cik in cik_map.items():
        days_by_cik[cik].add(day)

    fcf_by_day_cik = {}
    shares_by_day_cik = {}
    sources = defaultdict(int)
    found = 0
    share_ciks = 0
    base.reject_holdout(COMPANYFACTS)
    with zipfile.ZipFile(COMPANYFACTS) as archive:
        names = {Path(name).stem.upper(): name for name in archive.namelist()}
        for n_cik, (cik, mapped_days) in enumerate(days_by_cik.items(), start=1):
            if n_cik % 200 == 0:
                print(f"STAGE companyfacts {n_cik}/{len(days_by_cik)}", flush=True)
            member = names.get(f"CIK{cik}")
            if member is None:
                continue
            try:
                payload = json.loads(archive.read(member))
                base.assert_payload_dates(payload, limit)
                series = base.fundamentals._company_series(payload)
            except (json.JSONDecodeError, UnicodeDecodeError, ValueError):
                continue
            found += 1
            share_rows, source = share_observations(payload)
            if share_rows:
                share_ciks += 1
                sources[source] += 1
                if share_rows_out is not None:
                    share_rows_out[cik] = share_rows

            for day in mapped_days:
                cash_ttm, cash_end, _ = base.fundamentals._ttm(
                    series["operating_cash_flow"], day
                )
                capex_ttm, capex_end, _ = base.fundamentals._ttm(
                    series["capex"], day
                )
                if (cash_ttm is not None and capex_ttm is not None
                        and cash_end and capex_end
                        and abs((cash_end - capex_end).days) <= 60):
                    fcf = float(cash_ttm - abs(capex_ttm))
                    if math.isfinite(fcf):
                        fcf_by_day_cik[(day, cik)] = fcf

                shares = shares_asof(share_rows, day)
                if shares is not None:
                    shares_by_day_cik[(day, cik)] = {
                        "value": float(shares["value"]),
                        "end": shares["end"],
                        "filed": shares["filed"],
                        "source": source,
                    }

    return fcf_by_day_cik, shares_by_day_cik, {
        "mapped_ciks": len(days_by_cik),
        "companyfacts_files_found": found,
        "ciks_with_historical_shares": share_ciks,
        "point_in_time_fcf_points": len(fcf_by_day_cik),
        "point_in_time_shares_points": len(shares_by_day_cik),
        "share_tag_sources": dict(sources),
        "filing_cutoff": "只使用 filed < signal_date 且 end <= signal_date 的SEC观察值",
        "share_freshness_days": MAX_SHARE_AGE_DAYS,
        "fcf_definition": "经营活动现金流TTM减去资本开支TTM绝对值；两个申报期末相差不超过60日",
    }


# 偏差修复开关的默认值全部关闭。main() 不读取这些开关，原始循环保持不动。
# 审计采用的路径是下面的 build_fcf_targets / simulate_fixed，三者全开。
DELIST_GAP_SESSIONS = 10
PRIMARY_DELIST_RETURN = -0.30


def load_split_suffix(max_date: date | None = None) -> tuple[dict, list[dict]]:
    """每个代码的拆股后缀乘积。后缀含该日及之后的全部拆股，用来把后复权价还原到申报股数口径。

    文件里只要有晚于 max_date 的行情日就报错，不在这里把越界行删掉再继续。
    """
    limit = base.SAMPLE_END if max_date is None else max_date
    base.ensure_parquet_max(base.DATA_DIR / "prices.parquet", "date", limit)
    connection = base.duckdb.connect()
    frame = connection.execute(
        """
        SELECT upper(ticker) AS ticker,
               CAST(date AS DATE) AS day,
               CAST(stock_splits AS DOUBLE) AS ratio
        FROM read_parquet(?)
        WHERE stock_splits IS NOT NULL AND stock_splits > 0 AND stock_splits <> 1
        """,
        [str(base.DATA_DIR / "prices.parquet")],
    ).df()
    connection.close()
    if frame.empty:
        return {}, []
    frame["ticker"] = frame["ticker"].map(base.normalize_symbol)
    frame["day"] = pd.to_datetime(frame["day"]).dt.date
    grouped = frame.groupby(["ticker", "day"], sort=True)["ratio"].agg(["min", "max", "median"])
    conflicts = []
    cleaned = []
    for (ticker, day), row in grouped.iterrows():
        if float(row["max"]) - float(row["min"]) > 1e-4:
            conflicts.append({
                "ticker": ticker,
                "day": day.isoformat(),
                "min": float(row["min"]),
                "max": float(row["max"]),
            })
        cleaned.append((ticker, day, float(row["median"])))
    cleaned_frame = pd.DataFrame(cleaned, columns=["ticker", "day", "ratio"])
    suffix = {}
    for ticker, rows in cleaned_frame.groupby("ticker", sort=False):
        rows = rows.sort_values("day")
        dates = list(rows["day"])
        ratios = list(rows["ratio"])
        products = [1.0] * (len(ratios) + 1)
        for index in range(len(ratios) - 1, -1, -1):
            products[index] = products[index + 1] * ratios[index]
        suffix[str(ticker)] = (dates, products)
    return suffix, conflicts


def suffix_product_after(suffix: dict, symbol: str, share_end: date) -> float:
    """申报期末之后的拆股乘积。价格若已后复权，这个乘积把价格和申报股数拉回同一口径。"""
    item = suffix.get(symbol)
    if not item:
        return 1.0
    dates, products = item
    lo, hi = 0, len(dates)
    while lo < hi:
        mid = (lo + hi) // 2
        if dates[mid] <= share_end:
            lo = mid + 1
        else:
            hi = mid
    return float(products[lo]) if lo < len(products) else 1.0


def build_fcf_targets(calendar: list[date], signal_days: list[date],
                      price_panel: pd.DataFrame, close_panel: pd.DataFrame,
                      membership: dict, cik_map: dict, fcf_values: dict,
                      share_rows_by_cik: dict, split_suffix: dict, *,
                      fix_a: bool, fix_c: bool, positions: int = POSITIONS,
                      min_history: int = MIN_HISTORY, max_gap: int = MAX_GAP,
                      max_share_age: int = MAX_SHARE_AGE_DAYS) -> tuple[dict, list[dict]]:
    """只生成 fcf_yield_only。选股仍是点时自由现金流收益率最高的 positions 只。

    FIX_A：候选资格改用信号日 t 的报价，不再读取 t+1 报价是否存在。
    FIX_C：市值 = 后复权收盘价 × 申报股数 × 申报期末之后的拆股乘积。
    """
    day_index = {day: index for index, day in enumerate(calendar)}
    month_end_positions = [
        index for index, day in enumerate(calendar)
        if index + 1 < len(calendar)
        and (calendar[index + 1].year, calendar[index + 1].month) != (day.year, day.month)
    ]
    month_end_slots = {index: slot for slot, index in enumerate(month_end_positions)}
    observed = price_panel.to_numpy(dtype=np.float64, copy=False)
    split_close = close_panel.to_numpy(dtype=np.float64, copy=False)
    symbols = list(price_panel.columns)
    symbol_index = {symbol: index for index, symbol in enumerate(symbols)}
    targets = {}
    daily = []

    for day in signal_days:
        index = day_index[day]
        slot = month_end_slots.get(index)
        if slot is None or slot + 1 >= len(month_end_positions):
            continue
        entry_index = index + 1
        if entry_index >= month_end_positions[slot + 1]:
            continue

        yield_raw = {}
        has_t1 = set()
        for symbol in membership.get(day, set()):
            column = symbol_index.get(symbol)
            if column is None:
                continue
            history = observed[index - 252:index + 1, column]
            if (len(history) != 253 or np.isfinite(history).sum() < min_history
                    or not np.isfinite(history[-22]) or not np.isfinite(history[0])
                    or history[0] <= 0
                    or np.diff(np.flatnonzero(np.isfinite(history))).max(initial=0) > max_gap):
                continue
            entry = observed[entry_index, column]
            spot = observed[index, column]
            t1_ok = bool(np.isfinite(entry) and entry > 0)
            t_ok = bool(np.isfinite(spot) and spot > 0)
            # FIX_A
            if fix_a:
                if not t_ok:
                    continue
            elif not t1_ok:
                continue

            cik = cik_map.get((day, symbol))
            if not cik:
                continue
            fcf = fcf_values.get((day, cik))
            shares = shares_asof(share_rows_by_cik.get(cik) or [], day, max_share_age)
            close = split_close[index, column]
            if (fcf is None or shares is None or not np.isfinite(close)
                    or close <= 0 or shares["value"] <= 0):
                continue
            # FIX_C
            factor = suffix_product_after(split_suffix, symbol, shares["end"]) if fix_c else 1.0
            market_cap = float(close * shares["value"] * factor)
            if market_cap <= 0:
                continue
            yield_value = float(fcf / market_cap)
            if not math.isfinite(yield_value):
                continue
            yield_raw[symbol] = yield_value
            if t1_ok:
                has_t1.add(symbol)

        chosen = []
        if len(yield_raw) >= positions:
            yield_rank = percentile(yield_raw)
            chosen = sorted(
                yield_rank, key=lambda symbol: (-yield_rank[symbol], symbol)
            )[:positions]
            targets[day] = chosen
        daily.append({
            "day": day,
            "yields": yield_raw,
            "has_t1": has_t1,
            "chosen": chosen,
        })
    return targets, daily


def _log_weight_changes(trades: list, day: date, before: dict, after: dict, reason: str) -> None:
    names = set(before).union(after)
    for symbol in names:
        left = float(before.get(symbol, 0.0))
        right = float(after.get(symbol, 0.0))
        if abs(left - right) <= 1e-12:
            continue
        trades.append({
            "date": day.isoformat(),
            "ticker": symbol,
            "action": reason,
            "weight_before": left,
            "weight_after": right,
        })


def simulate_with_ledger(calendar: list[date], panel: pd.DataFrame, targets: dict,
                         fee_bps: int) -> tuple[pd.Series, dict, list, list]:
    """与 base.simulate 同一套记账，额外留下月末持仓和成交。只用于原始结果留底。"""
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
    holdings = []
    trades = []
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
            before = dict(weights)
            sale_names = pending_sells.intersection(tradable)
            sale_turnover = sum(weights.get(symbol, 0.0) for symbol in sale_names)
            if sale_turnover > 0:
                post_cost = max(1e-12, 1.0 - fee_rate * sale_turnover)
                nav *= post_cost
                weights = {symbol: value / post_cost for symbol, value in weights.items()
                           if symbol not in sale_names}
                total_turnover += sale_turnover
                forced_sales += len(sale_names)
                _log_weight_changes(trades, day, before, weights, "deferred_sell")
            pending_sells.difference_update(sale_names)

        if weights:
            before = dict(weights)
            nav, weights, sold = base.trim_to_weight_cap(nav, weights, tradable, fee_rate)
            if sold > 0:
                total_turnover += sold
                cap_turnover += sold
                cap_days += 1
                _log_weight_changes(trades, day, before, weights, "cap_trim")

        names = execute_on.get(index)
        if names is not None:
            before = dict(weights)
            nav, weights, turnover, pending_sells = base.rebalance_to_targets(
                nav, weights, names, tradable, fee_rate
            )
            total_turnover += turnover
            _log_weight_changes(trades, day, before, weights, "rebalance")
            holdings.append({
                "date": day.isoformat(),
                "positions": [
                    {"ticker": symbol, "weight": float(value)}
                    for symbol, value in sorted(weights.items())
                ],
            })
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

    series = pd.Series({day: value for day, value in nav_rows}, dtype=float)
    audit = {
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
    return series, audit, holdings, trades


def _rebalance_reserved(nav: float, weights: dict, target_names: list[str],
                        tradable: set[str], fee_rate: float,
                        weight_cap: float) -> tuple[float, dict, float, set]:
    """与 base.rebalance_to_targets 相同，但空缺的目标名额保持现金，不摊给其他股票。"""
    frozen = {symbol: value for symbol, value in weights.items() if symbol not in tradable}
    eligible_targets = [symbol for symbol in target_names if symbol in tradable]
    slot_count = len(target_names)
    post_cost_nav = 1.0
    new_dollars = {}
    turnover = 0.0
    for _ in range(30):
        remaining = max(0.0, post_cost_nav - sum(frozen.values()))
        per_name = min(weight_cap * post_cost_nav,
                       remaining / slot_count if slot_count else 0.0)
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
    per_name = min(weight_cap * post_cost_nav,
                   remaining / slot_count if slot_count else 0.0)
    new_dollars = dict(frozen)
    new_dollars.update({symbol: per_name for symbol in eligible_targets})
    traded_names = set(weights).union(eligible_targets).intersection(tradable)
    turnover = sum(abs(new_dollars.get(symbol, 0.0) - weights.get(symbol, 0.0))
                   for symbol in traded_names)
    post_cost_nav = max(1e-12, 1.0 - fee_rate * turnover)
    normalized = {
        symbol: value / post_cost_nav
        for symbol, value in new_dollars.items() if value > 1e-15
    }
    pending_sells = set(normalized).difference(target_names)
    return nav * post_cost_nav, normalized, turnover, pending_sells


def _trim_cap(nav: float, weights: dict, tradable: set[str], fee_rate: float,
              weight_cap: float) -> tuple[float, dict, float]:
    sold = 0.0
    for _ in range(20):
        post_cost_nav = max(1e-12, 1.0 - fee_rate * sold)
        revised = sum(max(0.0, value - weight_cap * post_cost_nav)
                      for symbol, value in weights.items() if symbol in tradable)
        if abs(revised - sold) < 1e-12:
            sold = revised
            break
        sold = revised
    post_cost_nav = max(1e-12, 1.0 - fee_rate * sold)
    adjusted = {
        symbol: (min(value, weight_cap * post_cost_nav) if symbol in tradable else value)
        / post_cost_nav
        for symbol, value in weights.items()
        if value > 1e-15
    }
    return nav * post_cost_nav, adjusted, sold


def simulate_fixed(calendar: list[date], panel: pd.DataFrame, targets: dict, *,
                   commission_bps: float, slippage_bps: float, weight_cap: float,
                   delist_return: float, real_quote: np.ndarray, last_quote: np.ndarray,
                   execute_lag: int = 1, record: bool = False) -> tuple[pd.Series, dict]:
    """FIX_B：缺报价不前向填充。临时缺口沿用最近成交价，下一次真实报价一次性计入涨跌。

    连续缺报价超过 10 个交易日且之后再无报价时，在第 11 个缺失交易日计入退市收益并转为现金。
    退市不收手续费和滑点。手续费与滑点按双边换手分开扣。
    """
    observed = panel.to_numpy(dtype=np.float64, copy=False)
    symbols = list(panel.columns)
    symbol_index = {symbol: index for index, symbol in enumerate(symbols)}
    day_index = {day: index for index, day in enumerate(calendar)}
    execute_on = {}
    for signal_day, names in targets.items():
        if signal_day not in day_index:
            continue
        exec_index = day_index[signal_day] + execute_lag
        if exec_index < len(calendar):
            execute_on[exec_index] = names
    fee_rate = (commission_bps + slippage_bps) / 10_000.0
    nav = 1.0
    weights = {}
    pending_sells = set()
    last_mark = {}
    nav_rows = []
    holdings = []
    trades = []
    delist_events = []
    open_lots = {}
    holding_calendar_days = []
    holding_trading_days = []
    closed_calendar_days = []
    closed_trading_days = []
    first_invested = None
    total_turnover = 0.0
    missing_stock_days = 0
    temporary_gap_days = 0
    terminal_gap_days = 0
    carried_patch_days = 0

    def close_lots(index: int, day: date) -> None:
        for symbol in list(open_lots):
            if symbol not in weights:
                entry_index, entry_day = open_lots.pop(symbol)
                span_trading = index - entry_index
                span_calendar = (day - entry_day).days
                holding_trading_days.append(span_trading)
                holding_calendar_days.append(span_calendar)
                closed_trading_days.append(span_trading)
                closed_calendar_days.append(span_calendar)

    for index, day in enumerate(calendar):
        dropped = set()
        day_returns = {}
        if index and weights:
            for symbol in list(weights):
                column = symbol_index[symbol]
                if real_quote[index, column]:
                    price = float(observed[index, column])
                    previous = last_mark.get(symbol)
                    day_returns[symbol] = (
                        price / previous - 1.0 if previous is not None and previous > 0 else 0.0
                    )
                    last_mark[symbol] = price
                elif int(last_quote[column]) >= 0 and index == int(last_quote[column]) + DELIST_GAP_SESSIONS + 1:
                    day_returns[symbol] = float(delist_return)
                    dropped.add(symbol)
                    missing_stock_days += 1
                    terminal_gap_days += 1
                    delist_events.append({
                        "ticker": symbol,
                        "date": day.isoformat(),
                        "last_quote": calendar[int(last_quote[column])].isoformat(),
                        "weight": float(weights[symbol]),
                        "assumed_return": float(delist_return),
                    })
                else:
                    day_returns[symbol] = 0.0
                    missing_stock_days += 1
                    if int(last_quote[column]) > index:
                        temporary_gap_days += 1
                    else:
                        terminal_gap_days += 1
            portfolio_return = sum(weights[symbol] * day_returns.get(symbol, 0.0)
                                   for symbol in weights)
            gross = max(1e-12, 1.0 + portfolio_return)
            nav *= gross
            updated = {}
            for symbol, weight in weights.items():
                if symbol in dropped:
                    last_mark.pop(symbol, None)
                    continue
                growth = 1.0 + day_returns.get(symbol, 0.0)
                if growth <= 0.0:
                    last_mark.pop(symbol, None)
                    continue
                updated[symbol] = weight * growth / gross
            weights = updated
            if dropped:
                if record:
                    _log_weight_changes(trades, day, {
                        event["ticker"]: event["weight"] for event in delist_events
                        if event["date"] == day.isoformat()
                    }, {}, "delist")
                pending_sells.difference_update(dropped)

        names = execute_on.get(index)
        needed = set(weights)
        needed.update(pending_sells)
        if names is not None:
            needed.update(names)
        tradable = {
            symbol for symbol in needed
            if real_quote[index, symbol_index[symbol]]
        }
        if pending_sells:
            before = dict(weights)
            sale_names = pending_sells.intersection(tradable)
            sale_turnover = sum(weights.get(symbol, 0.0) for symbol in sale_names)
            if sale_turnover > 0:
                post_cost = max(1e-12, 1.0 - fee_rate * sale_turnover)
                nav *= post_cost
                weights = {
                    symbol: value / post_cost for symbol, value in weights.items()
                    if symbol not in sale_names
                }
                total_turnover += sale_turnover
                for symbol in sale_names:
                    last_mark.pop(symbol, None)
                if record:
                    _log_weight_changes(trades, day, before, weights, "deferred_sell")
            pending_sells.difference_update(sale_names)

        if weights:
            before = dict(weights)
            nav, weights, sold = _trim_cap(nav, weights, tradable, fee_rate, weight_cap)
            if sold > 0:
                total_turnover += sold
                if record:
                    _log_weight_changes(trades, day, before, weights, "cap_trim")
                for symbol in list(last_mark):
                    if symbol not in weights:
                        last_mark.pop(symbol, None)

        if names is not None:
            before = dict(weights)
            nav, weights, turnover, pending_sells = _rebalance_reserved(
                nav, weights, names, tradable, fee_rate, weight_cap
            )
            total_turnover += turnover
            for symbol in names:
                column = symbol_index.get(symbol)
                if column is not None and symbol in weights and real_quote[index, column]:
                    last_mark[symbol] = float(observed[index, column])
            for symbol in list(last_mark):
                if symbol not in weights:
                    last_mark.pop(symbol, None)
            if record:
                _log_weight_changes(trades, day, before, weights, "rebalance")
            if record:
                holdings.append({
                    "date": day.isoformat(),
                    "positions": [
                        {"ticker": symbol, "weight": float(value)}
                        for symbol, value in sorted(weights.items())
                    ],
                })
            if weights and first_invested is None:
                first_invested = day

        close_lots(index, day)
        for symbol in weights:
            if symbol not in open_lots:
                open_lots[symbol] = (index, day)
        nav_rows.append((day, nav))

    if calendar and open_lots:
        close_lots(len(calendar) - 1, calendar[-1])
        for symbol, (entry_index, entry_day) in open_lots.items():
            holding_trading_days.append((len(calendar) - 1) - entry_index)
            holding_calendar_days.append((calendar[-1] - entry_day).days)

    years = 0.0
    if first_invested is not None:
        years = (calendar[-1] - first_invested).days / 365.25
    audit = {
        "first_invested_session": first_invested.isoformat() if first_invested else None,
        "total_two_way_turnover_fraction": total_turnover,
        "annual_two_way_turnover": (total_turnover / years) if years > 0 else None,
        "commission_bps": commission_bps,
        "slippage_bps": slippage_bps,
        "missing_quote_stock_days": missing_stock_days,
        "temporary_gap_stock_days": temporary_gap_days,
        "terminal_gap_stock_days": terminal_gap_days,
        "delist_events": len(delist_events),
        "delist_return": delist_return,
        "average_holding_calendar_days": (
            float(np.mean(holding_calendar_days)) if holding_calendar_days else None
        ),
        "average_holding_trading_days": (
            float(np.mean(holding_trading_days)) if holding_trading_days else None
        ),
        "average_closed_holding_calendar_days": (
            float(np.mean(closed_calendar_days)) if closed_calendar_days else None
        ),
        "average_closed_holding_trading_days": (
            float(np.mean(closed_trading_days)) if closed_trading_days else None
        ),
        "closed_lot_count": len(closed_calendar_days),
        "lot_count_including_open": len(holding_calendar_days),
        "held_stock_days_over_50pct": [],
        "delist_event_rows": delist_events if record else [],
        "holdings": holdings if record else [],
        "trades": trades if record else [],
    }
    return pd.Series({day: value for day, value in nav_rows}, dtype=float), audit


def main() -> None:
    calendar, price_panel, benchmark_prices, no_trade, price_audit = base.load_prices(DATA_END)
    signal_days = base.month_end_sessions(calendar, DATA_END)
    membership, membership_audit = base.load_memberships(signal_days)
    cik_map, map_audit = base.load_cik_map(signal_days)
    fcf_values, shares_values, sec_audit = load_point_in_time_fcf_and_shares(
        cik_map, signal_days
    )
    symbols = list(price_panel.columns)
    close_panel, close_audit = load_split_adjusted_closes(calendar, symbols, no_trade)

    day_index = {day: index for index, day in enumerate(calendar)}
    month_end_positions = [
        index for index, day in enumerate(calendar)
        if index + 1 < len(calendar)
        and (calendar[index + 1].year, calendar[index + 1].month) != (day.year, day.month)
    ]
    month_end_slots = {index: slot for slot, index in enumerate(month_end_positions)}
    observed = price_panel.to_numpy(dtype=np.float64, copy=False)
    split_close = close_panel.to_numpy(dtype=np.float64, copy=False)
    symbol_index = {symbol: index for index, symbol in enumerate(symbols)}

    targets = {
        "fcf_yield_only": {},
        "momentum_12_1_only": {},
        "fcf_yield_momentum_50_50": {},
        "fcf_yield_momentum_dynamic_ic": {},
        "fcf_yield_positive_momentum_gate": {},
    }
    factor_ics = []
    feature_panels = {}
    forward_labels = {}
    label_end = {}
    dynamic_weight_history = []
    coverage = []

    for day in signal_days:
        index = day_index[day]
        slot = month_end_slots.get(index)
        if slot is None or slot + 1 >= len(month_end_positions):
            continue
        entry_index = index + 1
        exit_index = month_end_positions[slot + 1]
        if entry_index >= exit_index:
            continue

        momentum_raw = {}
        yield_raw = {}
        forward_raw = {}
        shares_eligible = 0
        for symbol in membership.get(day, set()):
            column = symbol_index.get(symbol)
            if column is None:
                continue
            history = observed[index - 252:index + 1, column]
            if (len(history) != 253 or np.isfinite(history).sum() < MIN_HISTORY
                    or not np.isfinite(history[-22]) or not np.isfinite(history[0])
                    or history[0] <= 0
                    or np.diff(np.flatnonzero(np.isfinite(history))).max(initial=0) > MAX_GAP):
                continue
            entry = observed[entry_index, column]
            if not np.isfinite(entry) or entry <= 0:
                continue
            momentum = float(history[-22] / history[0] - 1.0)
            if not math.isfinite(momentum):
                continue
            momentum_raw[symbol] = momentum

            cik = cik_map.get((day, symbol))
            if not cik:
                continue
            fcf = fcf_values.get((day, cik))
            shares = shares_values.get((day, cik))
            close = split_close[index, column]
            if shares is not None:
                shares_eligible += 1
            if (fcf is not None and shares is not None and np.isfinite(close)
                    and close > 0 and shares["value"] > 0):
                market_cap = float(close * shares["value"])
                if market_cap > 0:
                    yield_value = float(fcf / market_cap)
                    if math.isfinite(yield_value):
                        yield_raw[symbol] = yield_value

            exit_values = observed[entry_index:exit_index + 1, column]
            valid_exit = np.flatnonzero(np.isfinite(exit_values))
            if not len(valid_exit):
                continue
            last_exit = entry_index + int(valid_exit[-1])
            if exit_index - last_exit > MAX_GAP:
                continue
            exit_price = float(observed[last_exit, column])
            if exit_price > 0:
                forward_raw[symbol] = exit_price / float(entry) - 1.0

        yield_rank = percentile(yield_raw)
        momentum_rank = percentile(momentum_raw)
        common = sorted(set(yield_raw).intersection(momentum_raw))
        joint_yield_rank = percentile({symbol: yield_raw[symbol] for symbol in common})
        joint_momentum_rank = percentile({symbol: momentum_raw[symbol] for symbol in common})
        feature_panels[day] = {
            "fcf_yield": joint_yield_rank,
            "momentum": joint_momentum_rank,
        }
        forward_labels[day] = forward_raw
        label_end[day] = calendar[exit_index]

        if len(yield_rank) >= POSITIONS:
            targets["fcf_yield_only"][day] = sorted(
                yield_rank, key=lambda symbol: (-yield_rank[symbol], symbol)
            )[:POSITIONS]
        if len(momentum_rank) >= POSITIONS:
            targets["momentum_12_1_only"][day] = sorted(
                momentum_rank, key=lambda symbol: (-momentum_rank[symbol], symbol)
            )[:POSITIONS]
        joint_scores = {
            symbol: 0.5 * joint_yield_rank[symbol] + 0.5 * joint_momentum_rank[symbol]
            for symbol in common
        }
        positive_momentum_yield = {
            symbol: yield_raw[symbol]
            for symbol in set(yield_raw).intersection(momentum_raw)
            if momentum_raw[symbol] > 0
        }
        positive_momentum_rank = percentile(positive_momentum_yield)
        if len(joint_scores) >= POSITIONS:
            targets["fcf_yield_momentum_50_50"][day] = sorted(
                joint_scores, key=lambda symbol: (-joint_scores[symbol], symbol)
            )[:POSITIONS]
        if len(positive_momentum_rank) >= POSITIONS:
            targets["fcf_yield_positive_momentum_gate"][day] = sorted(
                positive_momentum_rank,
                key=lambda symbol: (-positive_momentum_rank[symbol], symbol),
            )[:POSITIONS]

        labeled = sorted(set(common).intersection(forward_raw))
        if len(labeled) >= 50:
            forward_rank = percentile({name: forward_raw[name] for name in labeled})
            factor_ics.append({
                "date": day.isoformat(),
                "fcf_yield_ic": correlation(
                    [joint_yield_rank[name] for name in labeled],
                    [forward_rank[name] for name in labeled],
                ),
                "momentum_ic": correlation(
                    [joint_momentum_rank[name] for name in labeled],
                    [forward_rank[name] for name in labeled],
                ),
            })

        coverage.append({
            "date": day.isoformat(),
            "point_in_time_members": len(membership.get(day, set())),
            "momentum_eligible": len(momentum_raw),
            "shares_eligible": shares_eligible,
            "fcf_yield_eligible": len(yield_raw),
            "joint_eligible": len(common),
            "joint_targets_available": len(joint_scores) >= POSITIONS,
            "positive_momentum_gate_eligible": len(positive_momentum_rank),
        })

    matured_ic_history = []
    processed_labels = set()
    for day in signal_days:
        panel = feature_panels.get(day)
        if panel is None:
            continue
        for prior_day in signal_days:
            if (prior_day >= day or prior_day in processed_labels
                    or label_end.get(prior_day, date.max) > day):
                continue
            prior_panel = feature_panels.get(prior_day)
            labels = forward_labels.get(prior_day, {})
            if prior_panel is not None:
                labeled = sorted(set(prior_panel["fcf_yield"]).intersection(labels))
                if len(labeled) >= 50:
                    label_rank = percentile({name: labels[name] for name in labeled})
                    fcf_ic = correlation(
                        [prior_panel["fcf_yield"][name] for name in labeled],
                        [label_rank[name] for name in labeled],
                    )
                    momentum_ic = correlation(
                        [prior_panel["momentum"][name] for name in labeled],
                        [label_rank[name] for name in labeled],
                    )
                    if fcf_ic is not None and momentum_ic is not None:
                        matured_ic_history.append({
                            "date": prior_day.isoformat(),
                            "fcf_yield_ic": fcf_ic,
                            "momentum_ic": momentum_ic,
                        })
            processed_labels.add(prior_day)
        matured_ic_history.sort(key=lambda row: row["date"])
        w_fcf, w_momentum, diagnostic = dynamic_weights(matured_ic_history)
        dynamic_scores = {
            symbol: w_fcf * fcf_rank + w_momentum * panel["momentum"][symbol]
            for symbol, fcf_rank in panel["fcf_yield"].items()
            if symbol in panel["momentum"]
        }
        if len(dynamic_scores) >= POSITIONS:
            targets["fcf_yield_momentum_dynamic_ic"][day] = sorted(
                dynamic_scores, key=lambda symbol: (-dynamic_scores[symbol], symbol)
            )[:POSITIONS]
        dynamic_weight_history.append({
            "date": day.isoformat(),
            "fcf_yield_weight": w_fcf,
            "momentum_weight": w_momentum,
            **diagnostic,
            "selected_count": len(dynamic_scores),
        })

    periods = {
        "development_2011_2020": (date(2011, 1, 1), date(2020, 12, 31)),
        "development_fold_2011_2014": (date(2011, 1, 1), date(2014, 12, 31)),
        "development_fold_2015_2018": (date(2015, 1, 1), date(2018, 12, 31)),
        "development_fold_2019_2020": (date(2019, 1, 1), date(2020, 12, 31)),
        "previously_exposed_2021_2024": (date(2021, 1, 1), date(2024, 12, 31)),
    }
    benchmarks = base.benchmark_nav(benchmark_prices)
    results = {}
    audits = {}
    for fee in FEES_BPS:
        fee_key = f"{fee}bp"
        results[fee_key] = {}
        audits[fee_key] = {}
        for model_name, model_targets in targets.items():
            nav, audit = base.simulate(calendar, price_panel, model_targets, fee)
            audits[fee_key][model_name] = audit
            invested = date.fromisoformat(audit["first_invested_session"])
            results[fee_key][model_name] = {}
            for period_name, (start, end) in periods.items():
                results[fee_key][model_name][period_name] = {
                    "strategy": base.performance(nav, start, end, invested),
                    "aligned_vs_SPY": base.aligned_performance(
                        nav, benchmarks["SPY"], start, end, invested
                    ),
                    "aligned_vs_QQQ": base.aligned_performance(
                        nav, benchmarks["QQQ"], start, end, invested
                    ),
                }

    result = {
        "version": "v47-pit-fcf-yield-momentum-dynamic-ic",
        "status": "exploratory_candidate_not_live",
        "research_hypothesis_source": "DeepSeek仅提出假设；本地代码固定规则计算并回测",
        "model": {
            "universe": "每个信号日的历史标普500成分股",
            "rebalance": "月末收盘形成信号，下一交易日收盘调仓",
            "positions": POSITIONS,
            "weight_cap": WEIGHT_CAP,
            "leverage": False,
            "long_only": True,
            "cost_bps_per_side": list(FEES_BPS),
            "momentum_definition": "复权收盘价12减1月动量，跳过最近约1个月",
            "fcf_yield_definition": "SEC点时TTM自由现金流除以市值；市值为当日拆股调整收盘价乘最近已申报普通股股数",
            "share_rule": "申报日早于信号日、观察期末不晚于信号日且不超过180日",
            "rank_rule": "候选分位排名；静态联合策略按自由现金流收益率和12减1月动量各50%等权",
            "dynamic_rule": "复用既有滚动IC规则：只用已成熟的前36个月IC，至少24个月后按正IC归一化，并向50/50收缩50%；否则等权",
            "ablation_models": [
                "fcf_yield_only",
                "momentum_12_1_only",
                "fcf_yield_momentum_50_50",
                "fcf_yield_positive_momentum_gate",
            ],
        },
        "data": {
            **price_audit,
            "split_adjusted_close_audit": close_audit,
            "point_in_time_membership": membership_audit,
            "cik_bridge": map_audit,
            "sec_companyfacts": sec_audit,
            "source_hashes": {
                name: base.digest(base.DATA_DIR / name) for name in (
                    "prices.parquet", "membership_intervals.parquet", "no_trade_days.csv",
                    "exit_gaps.csv", "recycled_tickers.csv",
                )
            },
        },
        "coverage": coverage,
        "factor_ic_diagnostics": factor_ics,
        "dynamic_weight_history": dynamic_weight_history,
        "simulation_audits": audits,
        "results": results,
        "acceptance": {
            "fresh_holdout": False,
            "candidate_periods_previously_reviewed": True,
            "net_cagr_gt_50_percent": False,
            "beats_spy_and_qqq": False,
            "passed": False,
        },
        "limitations": [
            "这是历史标普500成分股研究，不代表完整美股证券池；价格档案仍缺少完整退市回报。",
            "SEC普通股股数在部分双重股权类别公司中可能不代表全部经济权益；已按点时和180日新鲜度过滤，仍需覆盖审计。",
            "价格档案来源混合；市值使用拆股调整收盘价，动量和收益使用分红复权收盘价。",
            "本项目已看过这些历史区间，全部结果仅为诊断，不能作为独立验收或收益保证。",
            "本研究只做历史模拟，不发送任何订单。",
        ],
    }
    OUTPUT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

    summary = {}
    for model_name in targets:
        row = results["5bp"][model_name]
        summary[model_name] = {
            period: {
                "cagr": row[period]["strategy"]["cagr"],
                "max_drawdown": row[period]["strategy"]["max_drawdown"],
                "spy_cagr": row[period]["aligned_vs_SPY"]["benchmark"]["cagr"],
                "qqq_cagr": row[period]["aligned_vs_QQQ"]["benchmark"]["cagr"],
            }
            for period in periods
        }
    print(json.dumps({
        "output": str(OUTPUT),
        "data_last_session": price_audit["last_session"],
        "signal_months": len(signal_days),
        "target_months": {name: len(rows) for name, rows in targets.items()},
        "sec_coverage": sec_audit,
        "summary_5bp": summary,
        "acceptance": result["acceptance"],
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
