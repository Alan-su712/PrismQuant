"""SEC点时盈利变化惊喜、质量、增长与价格动量的隔离研究实验。"""

from __future__ import annotations

import importlib.util
import json
import math
import sys
import zipfile
from collections import defaultdict
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
EXPERIMENT = Path(__file__).resolve().parent
OUTPUT = EXPERIMENT / "result.json"
CHART = EXPERIMENT / "equity_curve.png"
V43_DIR = ROOT / "research" / "experiments" / "v43_pit_sp500_fundamental_momentum"
V46_PATH = ROOT / "research" / "experiments" / "v46_sue_momentum" / "run_backtest.py"
AUDIT_PACKAGES = ROOT / ".runtime" / "audit-venv" / "Lib" / "site-packages"
PROTOCOL = json.loads((EXPERIMENT / "protocol.json").read_text(encoding="utf-8"))
DATA_END = date.fromisoformat(PROTOCOL["data_end"])
SIGNAL_START = date.fromisoformat(PROTOCOL["signal_start"])
POSITIONS = int(PROTOCOL["portfolio"]["positions"])
FEES_BPS = tuple(PROTOCOL["portfolio"]["cost_bps_each_side"])

sys.path.append(str(AUDIT_PACKAGES))
sys.path.insert(0, str(V43_DIR))

import numpy as np
import pandas as pd
import run_backtest as base

_sue_spec = importlib.util.spec_from_file_location("v46_sue_helpers", V46_PATH)
if _sue_spec is None or _sue_spec.loader is None:
    raise RuntimeError("无法载入已审阅的SEC点时SUE计算函数")
sue_helpers = importlib.util.module_from_spec(_sue_spec)
_sue_spec.loader.exec_module(sue_helpers)


def _signal_days(calendar: list[date]) -> list[date]:
    return [
        day for index, day in enumerate(calendar)
        if SIGNAL_START <= day <= DATA_END
        and index + 1 < len(calendar)
        and (calendar[index + 1].year, calendar[index + 1].month) != (day.year, day.month)
    ]


def _load_financials_and_sue(cik_map: dict, signal_days: list[date]) -> tuple[dict, dict, dict]:
    if not base.COMPANYFACTS.exists():
        raise FileNotFoundError("缺少本地SEC CompanyFacts档案")
    days_by_cik: dict[str, set[date]] = defaultdict(set)
    for (day, _symbol), cik in cik_map.items():
        days_by_cik[str(cik).zfill(10)].add(day)

    metrics_by_day_cik, sue_by_day_cik = {}, {}
    files_found = 0
    with zipfile.ZipFile(base.COMPANYFACTS) as archive:
        names = {Path(name).stem.upper(): name for name in archive.namelist()}
        for cik, days in days_by_cik.items():
            member = names.get(f"CIK{cik}")
            if member is None:
                continue
            try:
                series = base.fundamentals._company_series(json.loads(archive.read(member)))
            except (json.JSONDecodeError, UnicodeDecodeError, ValueError):
                continue
            files_found += 1
            ordered_days = sorted(days)
            for day in ordered_days:
                metrics = base.fundamentals._company_metrics(series, day)
                if metrics:
                    metrics_by_day_cik[(day, cik)] = metrics
            for day, score in sue_helpers._sue_timeline(series["net_income"], ordered_days).items():
                sue_by_day_cik[(day, cik)] = score

    return metrics_by_day_cik, sue_by_day_cik, {
        "mapped_ciks": len(days_by_cik),
        "sec_files_found": files_found,
        "financial_points": len(metrics_by_day_cik),
        "sue_points": len(sue_by_day_cik),
        "filing_cutoff": "filed < signal_date 且 period end <= signal_date",
        "sue_definition": "最近季度净利润同比变化除以前8个已知季度同比变化的样本标准差；不等同分析师预期惊喜",
    }


def _build_targets(calendar: list[date], panel: pd.DataFrame, signal_days: list[date],
                   memberships: dict, cik_map: dict, metrics: dict, sue: dict) -> tuple[dict, dict]:
    prices = panel.to_numpy(dtype=np.float64, copy=False)
    symbols = list(panel.columns)
    symbol_index = {symbol: index for index, symbol in enumerate(symbols)}
    day_index = {day: index for index, day in enumerate(calendar)}
    targets = {name: {} for name in PROTOCOL["candidate_models"]}
    coverage = []

    for day in signal_days:
        index = day_index[day]
        rows = []
        momentum_eligible = 0
        financial_eligible = 0
        for symbol in sorted(memberships.get(day, set())):
            column = symbol_index.get(symbol)
            if column is None:
                continue
            history = prices[index - 252:index + 1, column]
            if len(history) != 253 or np.isfinite(history).sum() < base.MIN_HISTORY:
                continue
            observed = np.flatnonzero(np.isfinite(history))
            if (len(observed) < 2 or np.diff(observed).max() > base.MAX_GAP
                    or not np.isfinite(history[-1]) or not np.isfinite(history[-22])
                    or not np.isfinite(history[0]) or history[0] <= 0):
                continue
            momentum_eligible += 1
            cik = cik_map.get((day, symbol))
            if not cik:
                continue
            firm = str(cik).zfill(10)
            fundamental = metrics.get((day, firm))
            sue_score = sue.get((day, firm))
            if not fundamental or sue_score is None or not math.isfinite(float(sue_score)):
                continue
            selected = {name: fundamental.get(name) for name in (
                "operating_margin", "fcf_margin", "roa", "revenue_growth",
                "net_income_growth", "revenue_growth_acceleration",
            )}
            if (selected["revenue_growth"] is None or not any(
                    selected[name] is not None for name in ("operating_margin", "fcf_margin", "roa"))):
                continue
            financial_eligible += 1
            rows.append({
                "symbol": symbol,
                "sue_raw": float(sue_score),
                "momentum_raw": float(history[-22] / history[0] - 1.0),
                **selected,
            })

        model_counts = {name: 0 for name in targets}
        if len(rows) >= POSITIONS:
            frame = pd.DataFrame(rows).set_index("symbol").sort_index()
            ranked = frame.rank(method="average", pct=True)
            quality = ranked[["operating_margin", "fcf_margin", "roa"]].mean(axis=1, skipna=True)
            growth = ranked[["revenue_growth", "net_income_growth", "revenue_growth_acceleration"]].mean(
                axis=1, skipna=True
            )
            factor_ranks = {
                "sue": ranked["sue_raw"],
                "quality": quality,
                "growth": growth,
                "momentum": ranked["momentum_raw"],
            }
            for model, weights in PROTOCOL["candidate_models"].items():
                score = sum(float(weight) * factor_ranks[factor] for factor, weight in weights.items())
                picks = sorted(score.index, key=lambda name: (-float(score.loc[name]), name))[:POSITIONS]
                targets[model][day] = picks
                model_counts[model] = len(picks)
        coverage.append({
            "date": day.isoformat(),
            "point_in_time_members": len(memberships.get(day, set())),
            "momentum_eligible": momentum_eligible,
            "sue_and_financial_eligible": financial_eligible,
            "created_positions": model_counts,
        })

    return targets, {"signal_months": len(signal_days), "created_months": {
        name: len(rows) for name, rows in targets.items()
    }, "monthly_coverage": coverage}


def _results(calendar: list[date], panel: pd.DataFrame, targets: dict) -> tuple[dict, dict]:
    benchmarks = base.benchmark_nav({name: panel[name].dropna().astype(float)
                                    for name in ("SPY", "QQQ")})
    periods = {
        "development_2011_2014": (date(2011, 1, 1), date(2014, 12, 31)),
        "development_2015_2018": (date(2015, 1, 1), date(2018, 12, 31)),
        "development_2019_2020": (date(2019, 1, 1), date(2020, 12, 31)),
        "previously_exposed_diagnostic_2021_2024": (date(2021, 1, 1), date(2024, 12, 31)),
        "full_2011_2024_diagnostic": (date(2011, 1, 1), date(2024, 12, 31)),
    }
    output, curves = {}, {}
    for model, target_days in targets.items():
        output[model] = {}
        curves[model] = {}
        for fee in FEES_BPS:
            nav, audit = base.simulate(calendar, panel, target_days, fee)
            invested = date.fromisoformat(audit["first_invested_session"]) if audit.get("first_invested_session") else None
            name = f"{fee}bp_per_side"
            output[model][name] = {"simulation_audit": audit, "periods": {}}
            for period, (start, end) in periods.items():
                output[model][name]["periods"][period] = {
                    "strategy": base.performance(nav, start, end, invested),
                    "aligned_vs_SPY": base.aligned_performance(nav, benchmarks["SPY"], start, end, invested),
                    "aligned_vs_QQQ": base.aligned_performance(nav, benchmarks["QQQ"], start, end, invested),
                }
            if fee == 5:
                curves[model] = {day.isoformat(): float(value) for day, value in nav.items()}
    benchmark_curves = {name: {day.isoformat(): float(value) for day, value in series.items()}
                        for name, series in benchmarks.items()}
    return output, {"strategies_5bp": curves, "benchmarks": benchmark_curves}


def _write_chart(curves: dict) -> None:
    lean_packages = ROOT / ".venv-lean" / "Lib" / "site-packages"
    if lean_packages.exists():
        sys.path.append(str(lean_packages))
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import matplotlib.dates as mdates
    from matplotlib import font_manager

    font_path = Path(r"C:\Windows\Fonts\msyh.ttc")
    if font_path.exists():
        plt.rcParams["font.family"] = font_manager.FontProperties(fname=str(font_path)).get_name()
    baseline_date = "2010-12-31"
    fig, ax = plt.subplots(figsize=(12, 6), dpi=160, facecolor="white")
    ax.set_facecolor("white")
    for model, series in curves["strategies_5bp"].items():
        baseline = float(series.get(baseline_date, 1.0))
        points = sorted((day, value / baseline) for day, value in series.items()
                        if day >= baseline_date)
        ax.plot([date.fromisoformat(day) for day, _ in points], [value for _, value in points],
                label=model.replace("_", " "))
    for name, series in curves["benchmarks"].items():
        base_value = float(series[baseline_date])
        points = sorted((day, value / base_value) for day, value in series.items()
                        if day >= baseline_date)
        ax.plot([date.fromisoformat(day) for day, _ in points], [value for _, value in points],
                label=f"{name}（复权持有）", linestyle="--", alpha=0.8)
    ax.set_title("V49：固定点时因子组合与基准净值")
    ax.set_ylabel("累计净值（2010年末 = 1）")
    ax.xaxis.set_major_locator(mdates.YearLocator(2))
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%Y"))
    ax.grid(True, alpha=0.25)
    ax.legend(loc="upper left", fontsize=8)
    fig.tight_layout()
    fig.savefig(CHART)
    plt.close(fig)


def main() -> None:
    print("读取历史价格、点时成分与SEC财报档案……", flush=True)
    calendar, panel, _benchmarks, _no_trade, price_audit = base.load_prices(DATA_END)
    signal_days = _signal_days(calendar)
    memberships, membership_audit = base.load_memberships(signal_days)
    cik_map, map_audit = base.load_cik_map(signal_days)
    metrics, sue, sec_audit = _load_financials_and_sue(cik_map, signal_days)
    targets, coverage = _build_targets(calendar, panel, signal_days, memberships, cik_map, metrics, sue)
    results, curves = _results(calendar, panel, targets)
    result = {
        "version": PROTOCOL["version"],
        "status": PROTOCOL["stage"],
        "protocol": PROTOCOL,
        "data": {
            **price_audit,
            "point_in_time_membership": membership_audit,
            "point_in_time_cik_map": map_audit,
            "sec_companyfacts": sec_audit,
            "source_snapshot_sha256": {
                name: base.digest(base.DATA_DIR / name)
                for name in ("prices.parquet", "membership_intervals.parquet", "no_trade_days.csv")
            },
        },
        "coverage": coverage,
        "results": results,
        "curve_5bp": curves,
        "no_lookahead_audits": {
            "membership": "每个信号日按历史成分起止区间筛选",
            "cik_mapping": "只取信号日当天证券映射",
            "fundamentals_and_sue": "仅用 filed < signal_date 且 period end <= signal_date 的SEC观察值",
            "momentum": "使用信号日可见的复权收盘价；12减1动量跳过最近21个交易日",
            "execution": "收盘形成信号，下一交易日收盘模拟成交",
            "future_data_candidate_filter": "未使用信号日之后的价格或可用性筛选候选",
        },
        "limitations": [
            "SUE为净利润变化代理，不含历史分析师一致预期，也不等同标准化分析师预期差。",
            "行情为混合历史档案；历史成分点时覆盖不等于完整退市收益覆盖。",
            "数据与多个历史区间已被项目既有研究查看；2021—2024仅作已暴露诊断，不是独立留出。",
            "此结果不用于选择两个候选中的胜者，也不代表未来收益。",
            "不调用DeepSeek，不读取账户数据，不发送订单。",
        ],
        "acceptance": {
            "fresh_holdout": False,
            "net_cagr_strictly_over_50_percent": False,
            "beats_spy_and_qqq_on_unexposed_holdout": False,
            "passed": False,
        },
    }
    OUTPUT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    _write_chart(curves)
    print(json.dumps({
        "output": str(OUTPUT),
        "chart": str(CHART),
        "signal_months": coverage["signal_months"],
        "created_months": coverage["created_months"],
        "sec": sec_audit,
        "models_5bp": {
            model: values["5bp_per_side"]["periods"]
            for model, values in results.items()
        },
        "acceptance": result["acceptance"],
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
