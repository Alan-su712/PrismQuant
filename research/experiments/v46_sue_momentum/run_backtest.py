"""SEC点时季度盈利变化与价格动量的探索性组合回测。"""

from __future__ import annotations

import json
import math
import sys
import zipfile
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd


ROOT = Path(__file__).resolve().parents[3]
V42_DIR = ROOT / "research" / "experiments" / "v42_nasdaq_wiki_walkforward"
sys.path.append(str(ROOT / ".runtime" / "audit-venv" / "Lib" / "site-packages"))
sys.path.insert(0, str(V42_DIR))
import run_backtest as base


EXPERIMENT = Path(__file__).resolve().parent
OUTPUT = EXPERIMENT / "result.json"
COMPANYFACTS = ROOT / "data_clean" / "pre2025" / "companyfacts.zip"
DEV_START = date(2014, 1, 1)
DEV_END = date(2016, 12, 31)
DIAGNOSTIC_START = date(2017, 1, 1)
DIAGNOSTIC_END = date(2018, 3, 27)
POSITIONS = base.POSITIONS
MAX_IC_MONTHS = 36
MIN_IC_MONTHS = 24
FEES_BPS = (5, 10)
PERIOD_DAYS_MATCH_MIN = 330
PERIOD_DAYS_MATCH_MAX = 400
SEASONAL_CHANGES_FOR_SCALE = 8


def _replace_latest(target: dict, key, row: dict) -> None:
    prior = target.get(key)
    if prior is None or row["filed"] > prior["filed"]:
        target[key] = row


def _quarterly_values_asof(direct: dict, ytd: dict, annual: dict) -> dict[date, float]:
    quarters = {end: row["value"] for end, row in direct.items()}
    ytd_rows = list(ytd.values())

    for row in ytd_rows:
        if row["days"] < 120 or row["days"] > 320:
            continue
        prior_ytd = [
            prior for prior in ytd_rows
            if prior["start"] == row["start"]
            and 60 <= (row["end"] - prior["end"]).days <= 120
            and prior["days"] < row["days"]
        ]
        if prior_ytd and row["end"] not in quarters:
            prior = max(prior_ytd, key=lambda item: item["end"])
            quarters[row["end"]] = row["value"] - prior["value"]

    for annual_row in annual.values():
        q3_ytd = [
            row for row in ytd_rows
            if abs((row["start"] - annual_row["start"]).days) <= 14
            and 60 <= (annual_row["end"] - row["end"]).days <= 120
            and 230 <= row["days"] <= 320
        ]
        if q3_ytd and annual_row["end"] not in quarters:
            latest_ytd = max(q3_ytd, key=lambda item: item["end"])
            quarters[annual_row["end"]] = annual_row["value"] - latest_ytd["value"]
    return quarters


def _sue_from_quarters(quarters: dict[date, float]) -> float | None:
    ordered = sorted(quarters.items())
    seasonal_changes = []
    for end, value in ordered:
        prior = [
            (prior_end, prior_value) for prior_end, prior_value in ordered
            if PERIOD_DAYS_MATCH_MIN <= (end - prior_end).days <= PERIOD_DAYS_MATCH_MAX
        ]
        if not prior:
            continue
        _prior_end, prior_value = min(
            prior, key=lambda item: abs((end - item[0]).days - 365)
        )
        seasonal_changes.append((end, value - prior_value))

    if len(seasonal_changes) <= SEASONAL_CHANGES_FOR_SCALE:
        return None
    current_change = seasonal_changes[-1][1]
    historical = np.asarray(
        [value for _end, value in seasonal_changes[-SEASONAL_CHANGES_FOR_SCALE - 1:-1]],
        dtype=np.float64,
    )
    scale = float(np.std(historical, ddof=1))
    if not math.isfinite(scale) or scale <= 1e-9:
        return None
    score = current_change / scale
    return float(score) if math.isfinite(score) else None


def _sue_timeline(rows: list[dict], signal_days: list[date]) -> dict[date, float]:
    observations = sorted(rows, key=lambda row: (row["filed"], row["end"], row["form"]))
    direct, ytd, annual = {}, {}, {}
    pointer = 0
    result = {}

    for day in sorted(signal_days):
        while pointer < len(observations) and observations[pointer]["filed"] < day:
            row = observations[pointer]
            pointer += 1
            if row["end"] > day or row["start"] is None:
                continue
            form = row["form"]
            duration = row["days"]
            if form.startswith("10-Q"):
                if 60 <= duration <= 120:
                    _replace_latest(direct, row["end"], row)
                if 120 < duration <= 320:
                    _replace_latest(ytd, (row["start"], row["end"]), row)
            elif form.startswith(("10-K", "20-F", "40-F")) and 320 <= duration <= 410:
                _replace_latest(annual, row["end"], row)

        quarters = _quarterly_values_asof(direct, ytd, annual)
        sue = _sue_from_quarters(quarters)
        if sue is not None:
            result[day] = sue
    return result


def load_point_in_time_metrics(cik_map: dict, signal_days: list[date]) -> tuple[dict, dict, dict]:
    days_by_cik = {}
    for (day, _symbol), cik in cik_map.items():
        days_by_cik.setdefault(cik, set()).add(day)

    metrics_by_day_cik, sue_by_day_cik = {}, {}
    found = 0
    with zipfile.ZipFile(COMPANYFACTS) as archive:
        names = {Path(name).stem.upper(): name for name in archive.namelist()}
        for cik, mapped_days in days_by_cik.items():
            member = names.get(f"CIK{cik}")
            if member is None:
                continue
            try:
                series = base.fundamentals._company_series(json.loads(archive.read(member)))
            except (json.JSONDecodeError, UnicodeDecodeError, ValueError):
                continue
            found += 1
            days = sorted(mapped_days)
            for day in days:
                metrics = base.fundamentals._company_metrics(series, day)
                if metrics:
                    metrics_by_day_cik[(day, cik)] = metrics
            for day, sue in _sue_timeline(series["net_income"], days).items():
                sue_by_day_cik[(day, cik)] = sue

    return metrics_by_day_cik, sue_by_day_cik, {
        "mapped_ciks": len(days_by_cik),
        "sec_files_found": found,
        "fundamental_points": len(metrics_by_day_cik),
        "sue_points": len(sue_by_day_cik),
        "filing_cutoff": "只使用 filed < signal_date 且 end <= signal_date 的财报观察值",
        "sue_definition": "最近季度净利润同比变化，除以前8个已知季度同比变化的样本标准差",
    }


def rank_map(values: dict[str, float]) -> dict[str, float]:
    if not values:
        return {}
    return pd.Series(values, dtype=float).rank(method="average", pct=True).to_dict()


def _correlation(left: list[float], right: list[float]) -> float | None:
    if len(left) < 50 or len(left) != len(right):
        return None
    value = float(np.corrcoef(left, right)[0, 1])
    return value if math.isfinite(value) else None


def _dynamic_weights(history: list[dict]) -> tuple[float, float, dict]:
    recent = history[-MAX_IC_MONTHS:]
    if len(recent) < MIN_IC_MONTHS:
        return 0.5, 0.5, {"ic_months": len(recent), "mean_sue_ic": None,
                           "mean_momentum_ic": None}
    sue_mean = float(np.mean([row["sue_ic"] for row in recent]))
    momentum_mean = float(np.mean([row["momentum_ic"] for row in recent]))
    positive = [max(0.0, sue_mean), max(0.0, momentum_mean)]
    total = sum(positive)
    normalized = [0.5, 0.5] if total <= 0 else [value / total for value in positive]
    weights = [0.25 + 0.5 * value for value in normalized]
    return weights[0], weights[1], {
        "ic_months": len(recent),
        "mean_sue_ic": sue_mean,
        "mean_momentum_ic": momentum_mean,
    }


def main() -> None:
    calendar, price_panel, close_at_signal, adv_at_signal, signal_days, price_audit = base.load_prices()
    cik_map, map_audit = base.load_cik_map(signal_days)
    sec_metrics, sue_by_day_cik, sec_audit = load_point_in_time_metrics(cik_map, signal_days)
    feature_panels, _base_targets, base_coverage = base.make_feature_panels(
        calendar, price_panel, close_at_signal, adv_at_signal,
        signal_days, cik_map, sec_metrics,
    )

    features, coverage = {}, []
    for day, panel in feature_panels.items():
        sue_raw = {}
        for symbol in panel:
            cik = cik_map.get((day, symbol))
            value = sue_by_day_cik.get((day, cik)) if cik else None
            if value is not None and math.isfinite(value):
                sue_raw[symbol] = value
        sue_rank = rank_map(sue_raw)
        common = set(panel).intersection(sue_rank)
        if len(common) < POSITIONS:
            coverage.append({"date": day.isoformat(), "financial_candidates": len(panel),
                             "sue_candidates": len(common), "eligible": False})
            continue
        features[day] = {
            symbol: {
                "sue": sue_rank[symbol],
                "momentum": panel[symbol]["momentum"],
                "quality": panel[symbol]["quality"],
            }
            for symbol in common
        }
        coverage.append({"date": day.isoformat(), "financial_candidates": len(panel),
                         "sue_candidates": len(common), "eligible": True})

    labels, label_end = base.build_forward_labels(calendar, price_panel, features)
    targets = {name: {} for name in (
        "sue_only", "sue_momentum_50_50", "sue_quality_momentum_equal",
        "walkforward_sue_momentum",
    )}
    factor_ic_history = {}
    for day, panel in features.items():
        sue_score = {symbol: values["sue"] for symbol, values in panel.items()}
        momentum_score = {symbol: values["momentum"] for symbol, values in panel.items()}
        quality_score = {symbol: values["quality"] for symbol, values in panel.items()}
        for name, score in (("sue_only", sue_score),):
            targets[name][day] = sorted(score, key=lambda symbol: (-score[symbol], symbol))[:POSITIONS]
        equal_sue_momentum = {
            symbol: 0.5 * sue_score[symbol] + 0.5 * momentum_score[symbol]
            for symbol in panel
        }
        targets["sue_momentum_50_50"][day] = sorted(
            equal_sue_momentum, key=lambda symbol: (-equal_sue_momentum[symbol], symbol)
        )[:POSITIONS]
        equal_three = {
            symbol: (sue_score[symbol] + momentum_score[symbol] + quality_score[symbol]) / 3.0
            for symbol in panel
        }
        targets["sue_quality_momentum_equal"][day] = sorted(
            equal_three, key=lambda symbol: (-equal_three[symbol], symbol)
        )[:POSITIONS]

        outcome = labels.get(day)
        common = sorted(set(panel).intersection(outcome or {}))
        if len(common) >= 50:
            factor_ic_history[day] = {
                "sue_ic": _correlation([panel[name]["sue"] for name in common],
                                        [outcome[name] for name in common]),
                "momentum_ic": _correlation([panel[name]["momentum"] for name in common],
                                             [outcome[name] for name in common]),
            }
            if any(value is None for value in factor_ic_history[day].values()):
                factor_ic_history.pop(day)

    matured_history = []
    weight_history = []
    for day in sorted(features):
        for prior_day in sorted(factor_ic_history):
            if prior_day >= day or label_end.get(prior_day, date.max) > day:
                continue
            if any(row["date"] == prior_day for row in matured_history):
                continue
            matured_history.append({"date": prior_day, **factor_ic_history[prior_day]})
        matured_history.sort(key=lambda row: row["date"])
        w_sue, w_momentum, diagnostic = _dynamic_weights(matured_history)
        panel = features[day]
        scores = {
            symbol: w_sue * values["sue"] + w_momentum * values["momentum"]
            for symbol, values in panel.items()
        }
        targets["walkforward_sue_momentum"][day] = sorted(
            scores, key=lambda symbol: (-scores[symbol], symbol)
        )[:POSITIONS]
        weight_history.append({"date": day.isoformat(), "sue_weight": w_sue,
                               "momentum_weight": w_momentum, **diagnostic})

    benchmark_navs, benchmark_audit = base.load_benchmarks()
    periods = {
        "available_2011_2018": (base.VALIDATION_START, base.DATA_END),
        "diagnostic_development_2014_2016": (DEV_START, DEV_END),
        "previously_exposed_diagnostic_2017_2018": (DIAGNOSTIC_START, DIAGNOSTIC_END),
    }
    strategy_results, simulation_audit = {}, {}
    for fee in FEES_BPS:
        strategy_results[f"{fee}bp"] = {}
        simulation_audit[f"{fee}bp"] = {}
        for name, target_days in targets.items():
            nav, audit = base.simulate(calendar, price_panel, target_days, fee)
            simulation_audit[f"{fee}bp"][name] = audit
            invested = date.fromisoformat(audit["first_invested_session"])
            strategy_results[f"{fee}bp"][name] = {}
            for period_name, (start, end) in periods.items():
                strategy_results[f"{fee}bp"][name][period_name] = {
                    "strategy": base.performance(nav, start, end, invested),
                    "aligned_vs_SPY": base.aligned_performance(
                        nav, benchmark_navs["SPY"], start, end, invested
                    ),
                    "aligned_vs_QQQ": base.aligned_performance(
                        nav, benchmark_navs["QQQ"], start, end, invested
                    ),
                }

    ic_summary = {}
    for period_name, (start, end) in periods.items():
        for factor in ("sue_ic", "momentum_ic"):
            values = [
                row[factor] for day, row in factor_ic_history.items()
                if start <= day <= end
            ]
            ic_summary.setdefault(period_name, {})[factor] = {
                "months": len(values),
                "mean": float(np.mean(values)) if values else None,
                "positive_rate": float(np.mean(np.asarray(values) > 0)) if values else None,
            }

    result = {
        "version": "v46-sue-momentum-pit-exploration",
        "status": "exploratory_diagnostic_not_acceptance",
        "data": {
            **price_audit,
            "point_in_time_cik_map": map_audit,
            "sec_fundamentals": sec_audit,
            "benchmarks": benchmark_audit,
        },
        "model": {
            "universe": "Nasdaq WIKI历史日线中满足价格与流动性条件且可点时映射SEC的普通股",
            "factors": ["季度净利润同比变化除以前8个已知季度同比变化标准差", "12减1月动量"],
            "candidate_models": [
                "sue_only", "sue_momentum_50_50", "sue_quality_momentum_equal",
                "walkforward_sue_momentum",
            ],
            "positions": POSITIONS,
            "max_weight_per_stock": base.WEIGHT_CAP,
            "long_only": True,
            "leverage": False,
            "execution": "月末信号，下一交易日收盘调仓",
            "cost_bps_each_side": list(FEES_BPS),
        },
        "signal_coverage": coverage,
        "base_financial_signal_coverage": base_coverage,
        "factor_rank_ic_summary": ic_summary,
        "dynamic_weight_history": weight_history,
        "results": strategy_results,
        "simulation_audit": simulation_audit,
        "acceptance": {
            "fresh_holdout": False,
            "candidate_periods_previously_reviewed_elsewhere_in_project": True,
            "net_cagr_over_50_percent_and_beats_spy_qqq": False,
            "passed": False,
        },
        "no_lookahead_audits": {
            "filing_date": "季度财务观察值仅在 filed < signal_date 后可用",
            "quarter_end": "财报观察值 period end 不晚于信号日",
            "earnings_surprise_scale": "标准差只使用当前季度之前已知的8个同比变化",
            "forward_labels": "动态权重只读取 label_end 不晚于当前信号日的历史标签",
            "execution": "月末收盘后形成信号，下一交易日收盘执行",
        },
        "limitations": [
            "WIKI历史行情止于2018-03-27；证券身份、退市回收和点时CIK映射仍不完整。",
            "季度盈利变化代理财报惊喜，缺少当时的分析师一致预期，不等同于标准分析师惊喜。",
            "项目历史研究已查看相关验证区间，本结果只能作为新因子的诊断，不能作为独立验收。",
            "本轮未调用DeepSeek；财报文本解释仍未接入此研究模型。",
            "此研究只做历史模拟，不发送任何订单。",
        ],
    }
    OUTPUT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({
        "output": str(OUTPUT),
        "data_last_session": price_audit["end"],
        "sue_signal_months": len(features),
        "sue_factor_ic": ic_summary,
        "development_5bp": {
            name: value["diagnostic_development_2014_2016"]
            for name, value in strategy_results["5bp"].items()
        },
        "diagnostic_5bp": {
            name: value["previously_exposed_diagnostic_2017_2018"]
            for name, value in strategy_results["5bp"].items()
        },
        "acceptance": result["acceptance"],
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
