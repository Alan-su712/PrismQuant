"""修复前视偏差后的点时自由现金流收益率与动量诊断回测。"""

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
OUTPUT = EXPERIMENT / "result_split_basis_corrected_2016_2026.json"
COMPANYFACTS = base.COMPANYFACTS
DATA_END = date(2026, 10, 30)
FIRST_SIMULATION_SIGNAL = date(2015, 12, 31)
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
                               no_trade: set, signal_days: list[date],
                               max_date: date | None = None
                               ) -> tuple[pd.DataFrame, dict, dict]:
    limit = base.SAMPLE_END if max_date is None else max_date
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
    split_rows = connection.execute(
        """
        SELECT CAST(date AS DATE) AS day, upper(ticker) AS ticker, stock_splits
        FROM read_parquet(?)
        WHERE date > ? AND date <= ?
          AND stock_splits IS NOT NULL AND stock_splits > 0 AND stock_splits <> 1
        """,
        [str(base.DATA_DIR / "prices.parquet"), min(signal_days).isoformat(), DATA_END.isoformat()],
    ).fetchall()
    connection.close()

    splits_by_ticker = defaultdict(list)
    for split_day, ticker, ratio in split_rows:
        splits_by_ticker[base.normalize_symbol(ticker)].append((split_day, float(ratio)))
    restoration_factors = {}
    factor_values = []
    for ticker, events in splits_by_ticker.items():
        for day in signal_days:
            factor = math.prod(ratio for split_day, ratio in events if split_day > day)
            if factor != 1.0:
                restoration_factors[(day, ticker)] = factor
                factor_values.append(factor)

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
    return panel, restoration_factors, {
        "rows": int(len(raw)),
        "symbols": int(raw["ticker"].nunique()),
        "duplicate_symbol_days": duplicates,
        "no_trade_rows_masked": int(raw["actual_trade"].eq(False).sum()),
        "price_field": "拆股调整收盘价；按信号日之后已记录的拆股比率还原到当日股本单位，仅用于市值单位一致",
        "future_split_events_used_for_unit_restoration": len(split_rows),
        "signal_date_ticker_factors_restored": len(restoration_factors),
        "restoration_factor_min": min(factor_values) if factor_values else 1.0,
        "restoration_factor_max": max(factor_values) if factor_values else 1.0,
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


def shares_asof(rows: list[dict], day: date) -> dict | None:
    available = [
        row for row in rows
        if row["filed"] < day
        and row["end"] <= day
        and (day - row["end"]).days <= MAX_SHARE_AGE_DAYS
    ]
    if not available:
        return None
    return max(available, key=lambda row: (row["end"], row["filed"]))


def load_point_in_time_fcf_and_shares(cik_map: dict,
                                      signal_days: list[date],
                                      max_date: date | None = None) -> tuple[dict, dict, dict]:
    limit = base.SAMPLE_END if max_date is None else max_date
    if any(day > limit for day in signal_days):
        raise ValueError(f"companyfacts request extends after {limit.isoformat()}")
    base.reject_holdout(COMPANYFACTS)
    days_by_cik = defaultdict(set)
    for (day, _symbol), cik in cik_map.items():
        days_by_cik[cik].add(day)

    fcf_by_day_cik = {}
    shares_by_day_cik = {}
    sources = defaultdict(int)
    found = 0
    share_ciks = 0
    with zipfile.ZipFile(COMPANYFACTS) as archive:
        names = {Path(name).stem.upper(): name for name in archive.namelist()}
        for cik, mapped_days in days_by_cik.items():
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


def main() -> None:
    calendar, price_panel, benchmark_prices, no_trade, price_audit = base.load_prices(DATA_END)
    signal_days = base.month_end_sessions(calendar, DATA_END)
    membership, membership_audit = base.load_memberships(signal_days)
    cik_map, map_audit = base.load_cik_map(signal_days)
    fcf_values, shares_values, sec_audit = load_point_in_time_fcf_and_shares(
        cik_map, signal_days
    )
    symbols = list(price_panel.columns)
    close_panel, split_restoration_factors, close_audit = load_split_adjusted_closes(
        calendar, symbols, no_trade, signal_days
    )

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
                market_cap = float(
                    close * split_restoration_factors.get((day, symbol), 1.0)
                    * shares["value"]
                )
                if market_cap > 0:
                    yield_value = float(fcf / market_cap)
                    if math.isfinite(yield_value):
                        yield_raw[symbol] = yield_value

            entry = observed[entry_index, column]
            if np.isfinite(entry) and entry > 0:
                exit_values = observed[entry_index:exit_index + 1, column]
                valid_exit = np.flatnonzero(np.isfinite(exit_values))
                if len(valid_exit):
                    last_exit = entry_index + int(valid_exit[-1])
                    if exit_index - last_exit <= MAX_GAP:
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
        "全区间_2016_2026": (date(2016, 1, 1), DATA_END),
        "开发段_2016_2020": (date(2016, 1, 1), date(2020, 12, 31)),
        "已查看段_2021_2024": (date(2021, 1, 1), date(2024, 12, 31)),
        "近期段_2025_2026": (date(2025, 1, 1), DATA_END),
    }
    benchmarks = base.benchmark_nav(benchmark_prices)
    results = {}
    audits = {}
    simulation_targets = {
        name: {day: names for day, names in model_targets.items()
               if day >= FIRST_SIMULATION_SIGNAL}
        for name, model_targets in targets.items()
    }
    for fee in FEES_BPS:
        fee_key = f"{fee}bp"
        results[fee_key] = {}
        audits[fee_key] = {}
        for model_name, model_targets in simulation_targets.items():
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
        "version": "v48.1-pit-fcf-yield-momentum-split-basis-corrected",
        "status": "exploratory_candidate_not_live",
        "research_hypothesis_source": "DeepSeek仅提出假设；本地代码固定规则计算并回测",
        "model": {
            "universe": "每个信号日的历史标普500成分股",
            "rebalance": "月末收盘形成信号，下一交易日收盘调仓",
            "simulation_start": "2015-12-31收盘形成首个信号，2016年首个交易日执行；此前价格仅用于动量预热",
            "initial_balance_usd": 100000,
            "positions": POSITIONS,
            "weight_cap": WEIGHT_CAP,
            "leverage": False,
            "long_only": True,
            "cost_bps_per_side": list(FEES_BPS),
            "momentum_definition": "复权收盘价12减1月动量，跳过最近约1个月",
            "fcf_yield_definition": "SEC点时TTM自由现金流除以市值；拆股调整收盘价按信号日后已记录的拆股比率还原到信号日股本单位，再乘最近已申报普通股股数",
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
            "source_scope": "历史标普500点时成分股；混合历史行情档案，不是嘉信全市场行情",
            "future_price_used_in_candidate_screen": False,
            "forward_returns_used_only_for_matured_training_labels_and_diagnostics": True,
            "split_adjusted_close_audit": close_audit,
            "split_basis_restoration": "未来拆股事件仅用于撤销供应商对历史价格的追溯性股本单位缩放，以与当时申报股数配对；不作为候选特征、排序分数或收益标签",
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
            "价格档案来源混合；收益和基准使用分红复权收盘价，市值用拆股单位还原后的价格乘点时申报股数。拆股还原依赖供应商历史公司行动记录。",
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
