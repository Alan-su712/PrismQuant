"""只用开发区间验证发行人历史边界修正。"""

from __future__ import annotations

import json
import sys
import zipfile
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
RESEARCH = ROOT / "research"
sys.path.insert(0, str(RESEARCH))

import fundamental_momentum_backtest_v32 as engine
import us_largecap_model as base


OUTPUT = Path(__file__).resolve().parent / "issuer_cutoff_dev_results.json"
DEV_END = date(2023, 12, 31)
ISSUER_CUTOFFS = {
    "SPAI": date(2024, 8, 29),
    "MDA": date(2026, 3, 12),
    "MINE": date(2026, 1, 27),
}
DEV_WINDOWS = {
    "开发期一": (date(2017, 10, 31), date(2020, 12, 31)),
    "开发期二": (date(2021, 1, 1), date(2023, 12, 31)),
}


def run() -> Path:
    if OUTPUT.exists():
        raise RuntimeError("隔离实验结果已存在，停止覆盖")
    if not engine.ARCHIVE.exists():
        raise RuntimeError("缺少 SEC companyfacts 批量档案")

    engine.WINDOWS = DEV_WINDOWS
    market, _source_counts = base.load_market()
    market = {
        symbol: [row for row in rows if engine.HISTORY_START <= row["date"] <= DEV_END]
        for symbol, rows in market.items()
    }
    calendar = [row["date"] for row in market["SPY"]]
    eligible = engine._eligible_stock_symbols()
    symbols = (set(market) & eligible) - {"SPY", "QQQ"}
    market = {symbol: rows for symbol, rows in market.items()
              if symbol in symbols or symbol in {"SPY", "QQQ"}}
    ticker_map = engine._read_ticker_map()
    symbol_ciks = {symbol: ticker_map[symbol] for symbol in symbols if symbol in ticker_map}
    with zipfile.ZipFile(engine.ARCHIVE) as archive:
        archive_names = {Path(name).stem.upper(): name for name in archive.namelist()}

    rebalances = engine._monthly_positions(calendar)
    raw_by_day = {index: {} for index in rebalances}
    fundamentals_found = set()
    first_report_dates = {}
    with zipfile.ZipFile(engine.ARCHIVE) as archive:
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

    issuer_audit = []
    for ticker, listing_start in ISSUER_CUTOFFS.items():
        sec_start = first_report_dates.get(ticker)
        effective_start = max(listing_start, sec_start or listing_start)
        rows = market.get(ticker, [])
        excluded = sum(row["date"] < effective_start for row in rows)
        issuer_audit.append({
            "symbol": ticker,
            "verified_us_listing_start": listing_start.isoformat(),
            "sec_first_public_filing": sec_start.isoformat() if sec_start else None,
            "effective_price_history_start": effective_start.isoformat(),
            "development_rows_excluded": excluded,
            "development_rows_retained": len(rows) - excluded,
            "development_rows_available": len(rows),
        })
        if ticker in symbols:
            first_report_dates[ticker] = effective_start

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
        market, calendar, opens, closes, daily_returns, list(panels), panels, labels, price_breaks
    )
    evaluation = engine._evaluate(simulation["daily"], market, calendar, opens, closes)

    strategies = ("fundamental_momentum", "accrual_quality_momentum")
    result = {
        "experiment": "FM-RANK-3.29-issuer-cutoff-dev-only",
        "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "data_cutoff": DEV_END.isoformat(),
        "data_quality": {
            "price_source": "嘉信官方日线",
            "fundamental_source": "SEC companyfacts 官方申报数据",
            "price_start": calendar[0].isoformat(),
            "price_end": calendar[-1].isoformat(),
            "market_symbol_count": len(symbols),
            "sec_match_count": len(symbol_ciks),
            "fundamental_symbol_count": len(fundamentals_found),
            "price_row_count_through_cutoff": sum(len(rows) for rows in market.values()),
            "issuer_boundary_method": "价格历史起点取 SEC 首份可识别申报日与经核实的美国挂牌日起点中较晚者；零成交量价格不按幅度裁剪。",
            "issuer_boundaries": issuer_audit,
            "price_audit": price_audit,
            "known_limitations": [
                "使用当前代码清单且缺少完整退市回报，存在幸存者偏差。",
                "回报为拆股复权价格收益，不含股息再投资。",
                "开发区间已在此前研究中查看，本实验只作数据修正诊断，不是新样本外验收。",
            ],
        },
        "parameters": {
            "initial_capital_usd": engine.INITIAL_CAPITAL_USD,
            "holding_limit": engine.MAX_POSITIONS,
            "target_weight_per_stock": engine.MAX_WEIGHT,
            "rebalance_cost_bps_each_side": list(engine.REBALANCE_COSTS_BPS),
            "development_periods_only": list(DEV_WINDOWS),
            "accrual_quality_definition": "（TTM净利润－TTM经营现金流）/总资产取相反数，与12减1月动量各50%。",
        },
        "development_results": {
            strategy: {
                period: {
                    f"{bps}bp": evaluation["strategies"][strategy][period][f"{bps}bp"]
                    for bps in engine.REBALANCE_COSTS_BPS
                }
                for period in DEV_WINDOWS
            }
            for strategy in strategies
        },
        "benchmarks": {
            symbol: {
                period: {
                    f"{bps}bp": evaluation["benchmarks"][symbol][period][f"{bps}bp"]
                    for bps in engine.REBALANCE_COSTS_BPS
                }
                for period in DEV_WINDOWS
            }
            for symbol in ("SPY", "QQQ")
        },
        "schwab_fee_estimates": {
            strategy: evaluation["schwab_order_fee_estimates"]["strategies"].get(strategy)
            for strategy in strategies
        },
        "validation": {
            "strict_cagr_target": 0.5,
            "must_beat_spy_and_qqq_in_both_development_periods": True,
            "passes_development_screen": {
                strategy: all(
                    evaluation["strategies"][strategy][period][f"{bps}bp"]["cagr"] > 0.5
                    and all(
                        evaluation["strategies"][strategy][period][f"{bps}bp"]["cagr"]
                        > evaluation["benchmarks"][benchmark][period][f"{bps}bp"]["cagr"]
                        for benchmark in ("SPY", "QQQ")
                    )
                    for period in DEV_WINDOWS
                    for bps in engine.REBALANCE_COSTS_BPS
                )
                for strategy in strategies
            },
            "fresh_out_of_sample": False,
        },
    }
    OUTPUT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({
        "result_path": str(OUTPUT),
        "price_range": [calendar[0].isoformat(), calendar[-1].isoformat()],
        "issuer_boundaries": issuer_audit,
        "development_results": result["development_results"],
        "benchmarks": result["benchmarks"],
        "passes_development_screen": result["validation"]["passes_development_screen"],
    }, ensure_ascii=False))
    return OUTPUT


if __name__ == "__main__":
    run()
