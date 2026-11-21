"""仅用 2023 年底以前数据检验 100 只等权组合。"""

from __future__ import annotations

import csv
import json
import sys
import zipfile
from datetime import date, datetime
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[3]
RESEARCH = ROOT / "research"
sys.path.insert(0, str(RESEARCH))

import fundamental_momentum_backtest_v32 as engine
import us_largecap_model as base


OUTPUT_DIR = Path(__file__).resolve().parent
OUTPUT = OUTPUT_DIR / "top100_dev_results.json"
PREVIOUS_RESULT = ROOT / "research" / "experiments" / "v34_issuer_cutoff_dev" / "issuer_cutoff_dev_results.json"
DEV_END = date(2023, 12, 31)
DEV_WINDOWS = {
    "开发期一": (date(2017, 10, 31), date(2020, 12, 31)),
    "开发期二": (date(2021, 1, 1), date(2023, 12, 31)),
}
ISSUER_CUTOFFS = {
    "SPAI": date(2024, 8, 29),
    "MDA": date(2026, 3, 12),
    "MINE": date(2026, 1, 27),
}
POSITION_LIMIT = 100
WEIGHT_LIMIT = 0.0099
DAILY_WEIGHT_CAP = 0.0199


def _read_universe() -> tuple[dict[str, str], set[str]]:
    cache_keys = {}
    with engine.UNIVERSE_FILE.open("r", newline="", encoding="utf-8-sig") as handle:
        for row in csv.DictReader(handle):
            symbol = str(row.get("symbol") or "").strip().upper()
            cache_key = str(row.get("cache_key") or "").strip().upper()
            if symbol and cache_key:
                cache_keys.setdefault(symbol, cache_key)
    return cache_keys, engine._eligible_stock_symbols()


def _history(path: Path, ticker: str, mode: str) -> tuple[list[dict], int]:
    rows = base._load_schwab_csv(path, ticker, mode)
    selected = [
        row for row in rows
        if engine.HISTORY_START <= row["date"] <= DEV_END
    ]
    unique_dates = {row["date"] for row in selected}
    return selected, len(selected) - len(unique_dates)


def _load_benchmarks(mode: str) -> tuple[dict[str, list[dict]], list[date], dict[str, int]]:
    market = {}
    duplicates = {}
    for ticker in ("SPY", "QQQ"):
        path = base.SCHWAB_DAILY / f"{ticker.lower()}.csv"
        if not path.exists():
            raise RuntimeError(f"嘉信缓存缺少 {ticker} 日线")
        market[ticker], duplicates[ticker] = _history(path, ticker, mode)
    calendar = [row["date"] for row in market["SPY"]]
    if not calendar or calendar[-1] > DEV_END or "QQQ" not in market:
        raise RuntimeError("基准交易日历超出开发期或缺少数据")
    return market, calendar, duplicates


def _load_fundamentals(calendar: list[date], cache_keys: dict[str, str],
                       eligible: set[str], archive: zipfile.ZipFile) -> tuple[dict, dict, set[str], dict]:
    archive_names = {Path(name).stem.upper(): name for name in archive.namelist()}
    ticker_map = engine._read_ticker_map()
    symbol_ciks = {
        symbol: ticker_map[symbol]
        for symbol in eligible
        if symbol in ticker_map and f"CIK{ticker_map[symbol]:010d}" in archive_names
    }
    rebalances = engine._monthly_positions(calendar)
    raw_by_day = {index: {} for index in rebalances}
    first_report_dates = {}
    fundamentals_found = set()
    for ticker, cik in symbol_ciks.items():
        member = archive_names.get(f"CIK{cik:010d}")
        if member is None:
            continue
        series = engine._company_series(json.loads(archive.read(member)))
        first_report = engine._first_public_filing(series)
        if first_report:
            first_report_dates[ticker] = first_report
        for index in rebalances:
            metrics = engine._company_metrics(series, calendar[index - 1])
            if metrics:
                raw_by_day[index][ticker] = metrics
                fundamentals_found.add(ticker)
    return raw_by_day, first_report_dates, fundamentals_found, symbol_ciks


def _issuer_audit(cache_keys: dict[str, str], mode: str,
                  first_report_dates: dict[str, date]) -> list[dict]:
    audit = []
    for ticker, listing_start in ISSUER_CUTOFFS.items():
        cache_key = cache_keys.get(ticker, ticker).lower()
        path = base.SCHWAB_DAILY / f"{cache_key}.csv"
        rows, _duplicates = _history(path, ticker, mode) if path.exists() else ([], 0)
        sec_start = first_report_dates.get(ticker)
        effective_start = max(listing_start, sec_start or listing_start)
        retained = sum(row["date"] >= effective_start for row in rows)
        audit.append({
            "symbol": ticker,
            "verified_us_listing_start": listing_start.isoformat(),
            "sec_first_public_filing": sec_start.isoformat() if sec_start else None,
            "effective_price_history_start": effective_start.isoformat(),
            "development_rows_available": len(rows),
            "development_rows_excluded": len(rows) - retained,
            "development_rows_retained": retained,
        })
    return audit


def _prior_top67() -> dict:
    if not PREVIOUS_RESULT.exists():
        return {}
    previous = json.loads(PREVIOUS_RESULT.read_text(encoding="utf-8"))
    return previous.get("development_results", {}).get("accrual_quality_momentum", {})


def run() -> Path:
    if OUTPUT.exists():
        raise RuntimeError("隔离实验结果已存在，为避免覆盖停止")
    if not engine.ARCHIVE.exists():
        raise RuntimeError("缺少 SEC companyfacts 批量档案")
    mode = base._schwab_adjustment_mode()
    if mode not in {"raw", "split_adjusted", "total_return_adjusted"}:
        raise RuntimeError("嘉信日线复权口径未通过本机历史重叠行情校验")

    engine.WINDOWS = DEV_WINDOWS
    engine.MAX_POSITIONS = POSITION_LIMIT
    engine.MAX_WEIGHT = WEIGHT_LIMIT
    engine.DAILY_WEIGHT_CAP = DAILY_WEIGHT_CAP
    engine.REBALANCE_COSTS_BPS = (5, 10, 20)

    cache_keys, eligible = _read_universe()
    market, calendar, duplicate_rows = _load_benchmarks(mode)
    with zipfile.ZipFile(engine.ARCHIVE) as archive:
        raw_by_day, first_report_dates, fundamentals_found, symbol_ciks = _load_fundamentals(
            calendar, cache_keys, eligible, archive
        )

    issuer_audit = _issuer_audit(cache_keys, mode, first_report_dates)
    for item in issuer_audit:
        if item["symbol"] in fundamentals_found:
            first_report_dates[item["symbol"]] = date.fromisoformat(item["effective_price_history_start"])

    price_symbols = fundamentals_found | (set(ISSUER_CUTOFFS) & eligible)
    price_rows = 0
    for ticker in sorted(price_symbols):
        cache_key = cache_keys.get(ticker, ticker).lower()
        path = base.SCHWAB_DAILY / f"{cache_key}.csv"
        if not path.exists():
            continue
        rows, duplicates = _history(path, ticker, mode)
        if len(rows) < base.FEATURE_DAYS + 2:
            continue
        market[ticker] = rows
        duplicate_rows[ticker] = duplicates
        price_rows += len(rows)

    rebalance_indices = engine._monthly_positions(calendar)
    opens, closes, daily_returns, dollar_volumes, price_audit, price_breaks = engine._market_prices(
        market, calendar, first_report_dates
    )
    panels = {
        index: engine._features_at_date(raw, closes, dollar_volumes, index, price_breaks)
        for index, raw in raw_by_day.items()
    }
    labels = {
        index: engine._label_date(panel, opens, closes, index, price_breaks)
        for index, panel in panels.items()
    }
    simulation = engine._simulate(
        market, calendar, opens, closes, daily_returns,
        list(panels), panels, labels, price_breaks,
    )
    evaluation = engine._evaluate(simulation["daily"], market, calendar, opens, closes)

    strategy = "accrual_quality_momentum"
    periods = {}
    for period in DEV_WINDOWS:
        periods[period] = {
            f"{bps}bp": evaluation["strategies"][strategy][period][f"{bps}bp"]
            for bps in engine.REBALANCE_COSTS_BPS
        }
    benchmark_results = {
        symbol: {
            period: {
                f"{bps}bp": evaluation["benchmarks"][symbol][period][f"{bps}bp"]
                for bps in engine.REBALANCE_COSTS_BPS
            }
            for period in DEV_WINDOWS
        }
        for symbol in ("SPY", "QQQ")
    }
    accrual_candidate_counts = [
        sum(row.get("accrual_quality_hybrid") is not None for row in panel.values())
        for panel in panels.values()
    ]
    position_audit = simulation["position_audit"][strategy]
    held_contributions = sorted(
        position_audit.items(), key=lambda item: item[1]["weighted_return_sum"], reverse=True
    )
    top5_contribution = sum(row["weighted_return_sum"] for _, row in held_contributions[:5])
    total_contribution = sum(row["weighted_return_sum"] for row in position_audit.values())
    v34_comparison = _prior_top67()
    passes_target = all(
        periods[period][f"{bps}bp"]["cagr"] > 0.5
        and all(
            periods[period][f"{bps}bp"]["cagr"] > benchmark_results[benchmark][period][f"{bps}bp"]["cagr"]
            for benchmark in ("SPY", "QQQ")
        )
        for period in DEV_WINDOWS
        for bps in (5, 10)
    )
    result = {
        "experiment": "FM-RANK-3.29-top100-accrual-dev-only",
        "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "data_cutoff": DEV_END.isoformat(),
        "data_quality": {
            "price_source": "嘉信官方日线",
            "fundamental_source": "SEC companyfacts 官方申报数据",
            "schwab_adjustment_mode": mode,
            "price_start": calendar[0].isoformat(),
            "price_end": calendar[-1].isoformat(),
            "calendar_session_count": len(calendar),
            "rebalance_count": len(rebalance_indices),
            "eligible_universe_count": len(eligible),
            "sec_match_count": len(symbol_ciks),
            "fundamental_symbol_count": len(fundamentals_found),
            "price_symbol_count": len(market) - 2,
            "price_row_count_through_cutoff": price_rows,
            "duplicate_date_rows": sum(duplicate_rows.values()),
            "issuer_boundaries": issuer_audit,
            "price_audit": {
                key: value for key, value in price_audit.items()
                if key != "unverified_price_breaks"
            },
            "known_limitations": [
                "当前代码清单缺少完整历史成分与退市回报，存在幸存者偏差。",
                "嘉信拆股复权日线不含股息再投资。",
                "SEC companyfacts 按本地可见申报日期构造点时特征；无法验证历史重述是否完全消除。",
                "开发期结果已经被查看，只用于研究诊断，不是独立样本外验收。",
            ],
        },
        "parameters": {
            "initial_capital_usd": engine.INITIAL_CAPITAL_USD,
            "holding_limit": POSITION_LIMIT,
            "target_weight_per_stock": WEIGHT_LIMIT,
            "target_invested_weight": POSITION_LIMIT * WEIGHT_LIMIT,
            "daily_weight_cap": DAILY_WEIGHT_CAP,
            "rebalance_cost_bps_each_side": list(engine.REBALANCE_COSTS_BPS),
            "development_periods_only": list(DEV_WINDOWS),
            "strategy": "应计质量与12减1月动量各50%，每月调仓，最多持有100只股票。",
        },
        "development_results": {strategy: periods},
        "benchmarks": benchmark_results,
        "schwab_fee_estimates": {
            strategy: evaluation["schwab_order_fee_estimates"]["strategies"].get(strategy)
        },
        "portfolio_diagnostics": {
            "eligible_candidates_per_rebalance_min": min(accrual_candidate_counts, default=0),
            "eligible_candidates_per_rebalance_median": (
                float(np.median(accrual_candidate_counts)) if accrual_candidate_counts else 0
            ),
            "selected_count_per_rebalance_min": min(
                min(count, POSITION_LIMIT) for count in accrual_candidate_counts
            ) if accrual_candidate_counts else 0,
            "distinct_holdings": len(position_audit),
            "top_five_weighted_return_sum_share": (
                top5_contribution / total_contribution if total_contribution else None
            ),
            "largest_positive_contributors": [
                {"symbol": ticker, **row} for ticker, row in held_contributions[:10]
            ],
            "max_pre_trade_open_weight": simulation["max_pre_trade_open_weight"][strategy],
            "max_post_trade_open_weight": simulation["max_post_trade_open_weight"][strategy],
            "max_daily_close_weight": simulation["max_daily_close_weight"][strategy],
            "missing_open_audit": simulation["missing_open_audit"][strategy],
            "held_unverified_price_break_count": len(simulation["held_price_break_audit"][strategy]),
        },
        "top67_reference_from_v34": v34_comparison,
        "validation": {
            "strict_cagr_target": 0.5,
            "must_beat_spy_and_qqq_in_both_development_periods": True,
            "passes_development_screen": passes_target,
            "fresh_out_of_sample": False,
        },
    }
    OUTPUT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({
        "result_path": str(OUTPUT),
        "price_range": [calendar[0].isoformat(), calendar[-1].isoformat()],
        "data_quality": result["data_quality"],
        "development_results": result["development_results"],
        "benchmarks": benchmark_results,
        "portfolio_diagnostics": result["portfolio_diagnostics"],
        "passes_development_screen": passes_target,
    }, ensure_ascii=False))
    return OUTPUT


if __name__ == "__main__":
    run()
