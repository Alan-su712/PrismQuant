"""按月扩展训练的点时财务因子排序实验。"""

from __future__ import annotations

import json
import math
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
EXPERIMENT = Path(__file__).resolve().parent
OUTPUT = EXPERIMENT / "result.json"
CHART = EXPERIMENT / "equity_curve.png"
V43_DIR = ROOT / "research" / "experiments" / "v43_pit_sp500_fundamental_momentum"
AUDIT_PACKAGES = ROOT / ".runtime" / "audit-venv" / "Lib" / "site-packages"
PROTOCOL = json.loads((EXPERIMENT / "protocol.json").read_text(encoding="utf-8"))
DATA_END = date.fromisoformat(PROTOCOL["data_end"])
SIGNAL_START = date.fromisoformat(PROTOCOL["signal_start"])
FACTORS = tuple(PROTOCOL["factors"])
MIN_TRAIN_MONTHS = int(PROTOCOL["learner"]["minimum_matured_months"])
RIDGE_ALPHA = float(PROTOCOL["learner"]["ridge_alpha"])
POSITIONS = int(PROTOCOL["portfolio"]["positions"])
FEES_BPS = tuple(PROTOCOL["portfolio"]["cost_bps_each_side"])

sys.path.append(str(AUDIT_PACKAGES))
sys.path.insert(0, str(V43_DIR))

import numpy as np
import pandas as pd
import run_backtest as base


def _signal_days(calendar: list[date]) -> list[date]:
    return [
        day for index, day in enumerate(calendar)
        if SIGNAL_START <= day <= DATA_END and index + 1 < len(calendar)
        and (calendar[index + 1].year, calendar[index + 1].month) != (day.year, day.month)
    ]


def _features_by_month(calendar: list[date], panel: pd.DataFrame, signal_days: list[date],
                       memberships: dict, cik_map: dict, metrics: dict) -> tuple[list[dict], dict]:
    prices = panel.to_numpy(dtype=np.float64, copy=False)
    symbols = list(panel.columns)
    symbol_index = {symbol: index for index, symbol in enumerate(symbols)}
    day_index = {day: index for index, day in enumerate(calendar)}
    fundamental_factors = tuple(name for name in FACTORS if name != "momentum_12_1")
    frames: list[dict] = []
    coverage = []

    for day in signal_days:
        index = day_index[day]
        rows = []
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
            cik = cik_map.get((day, symbol))
            firm = str(cik).zfill(10) if cik else ""
            values = metrics.get((day, firm), {}) if firm else {}
            fundamental_values = {
                name: values.get(name)
                for name in fundamental_factors
            }
            available = sum(
                value is not None and math.isfinite(float(value))
                for value in fundamental_values.values()
            )
            if available < 2:
                continue
            rows.append({
                "symbol": symbol,
                **fundamental_values,
                "momentum_12_1": float(history[-22] / history[0] - 1.0),
            })

        frame = pd.DataFrame(rows).set_index("symbol") if rows else pd.DataFrame(columns=FACTORS)
        if len(frame) >= POSITIONS:
            ranked = frame.reindex(columns=FACTORS).rank(method="average", pct=True).fillna(0.5)
            frames.append({"date": day, "features": ranked})
        else:
            frames.append({"date": day, "features": pd.DataFrame(columns=FACTORS)})
        coverage.append({
            "date": day.isoformat(),
            "pit_members": len(memberships.get(day, set())),
            "eligible_names": int(len(frame)),
            "feature_month_created": bool(len(frame) >= POSITIONS),
        })
    return frames, {"signal_months": len(signal_days), "monthly": coverage}


def _labels_by_month(calendar: list[date], panel: pd.DataFrame,
                     frames: list[dict]) -> tuple[list[dict | None], list[date | None], dict]:
    day_index = {day: index for index, day in enumerate(calendar)}
    price = panel.to_numpy(dtype=np.float64, copy=False)
    symbol_index = {symbol: index for index, symbol in enumerate(panel.columns)}
    labels: list[dict | None] = [None] * len(frames)
    label_ends: list[date | None] = [None] * len(frames)
    coverage = []

    for month in range(len(frames) - 1):
        features = frames[month]["features"]
        if features.empty:
            continue
        signal_index = day_index[frames[month]["date"]]
        next_signal_index = day_index[frames[month + 1]["date"]]
        entry_index = signal_index + 1
        exit_index = next_signal_index + 1
        if exit_index >= len(calendar):
            continue
        returns = {}
        for symbol in features.index:
            column = symbol_index.get(symbol)
            if column is None:
                continue
            entry = price[entry_index, column]
            exit_price = price[exit_index, column]
            if np.isfinite(entry) and np.isfinite(exit_price) and entry > 0 and exit_price > 0:
                returns[symbol] = float(exit_price / entry - 1.0)
        if len(returns) < POSITIONS:
            continue
        label = pd.Series(returns, dtype=float).rank(method="average", pct=True)
        labels[month] = label.to_dict()
        label_ends[month] = calendar[exit_index]
        coverage.append({
            "signal_date": frames[month]["date"].isoformat(),
            "label_end": calendar[exit_index].isoformat(),
            "feature_names": int(len(features)),
            "known_forward_returns": int(len(returns)),
            "return_coverage": round(len(returns) / len(features), 4),
        })
    return labels, label_ends, {"labeled_months": sum(value is not None for value in labels), "monthly": coverage}


def _fit_ridge(frames: list[dict], labels: list[dict], train_months: list[int]) -> tuple[np.ndarray, float, float]:
    x_blocks, y_blocks, weight_blocks = [], [], []
    for month in train_months:
        frame = frames[month]["features"]
        label = labels[month]
        if frame.empty or not label:
            continue
        common = frame.index.intersection(label.keys())
        if len(common) < POSITIONS:
            continue
        x_blocks.append(frame.loc[common, list(FACTORS)].to_numpy(dtype=float))
        y_blocks.append(np.array([label[name] for name in common], dtype=float))
        weight_blocks.append(np.full(len(common), 1.0 / len(common)))
    if not x_blocks:
        raise ValueError("扩展训练窗口没有成熟的有效样本")
    x = np.vstack(x_blocks)
    y = np.concatenate(y_blocks)
    sample_weight = np.concatenate(weight_blocks)
    x_mean = np.average(x, axis=0, weights=sample_weight)
    y_mean = float(np.average(y, weights=sample_weight))
    centered_x = x - x_mean
    centered_y = y - y_mean
    gram = centered_x.T @ (centered_x * sample_weight[:, None])
    rhs = centered_x.T @ (centered_y * sample_weight)
    coefficients = np.linalg.solve(gram + RIDGE_ALPHA * np.eye(len(FACTORS)), rhs)
    intercept = y_mean - float(x_mean @ coefficients)
    return coefficients, intercept, float(len(train_months))


def _build_targets(calendar: list[date], frames: list[dict], labels: list[dict],
                   label_ends: list[date | None]) -> tuple[dict, list[dict]]:
    targets = {"expanding_ridge": {}, "equal_rank_baseline": {}}
    training_log = []
    for current, record in enumerate(frames):
        day = record["date"]
        features = record["features"]
        if len(features) < POSITIONS:
            continue
        baseline_score = features.mean(axis=1)
        baseline_names = sorted(baseline_score.index, key=lambda name: (-baseline_score[name], name))[:POSITIONS]
        targets["equal_rank_baseline"][day] = baseline_names

        matured = [
            month for month in range(current)
            if labels[month] is not None and label_ends[month] is not None
            and label_ends[month] <= day
        ]
        if len(matured) < MIN_TRAIN_MONTHS:
            training_log.append({"date": day.isoformat(), "matured_training_months": len(matured), "model_ready": False})
            continue
        coefficients, intercept, _ = _fit_ridge(frames, labels, matured)
        score = features[list(FACTORS)].to_numpy(dtype=float) @ coefficients + intercept
        ranked_scores = pd.Series(score, index=features.index)
        names = sorted(ranked_scores.index, key=lambda name: (-ranked_scores[name], name))[:POSITIONS]
        targets["expanding_ridge"][day] = names
        training_log.append({
            "date": day.isoformat(),
            "matured_training_months": len(matured),
            "model_ready": True,
            "coefficients": {name: float(value) for name, value in zip(FACTORS, coefficients)},
        })
    return targets, training_log


def _score(calendar: list[date], panel: pd.DataFrame, targets: dict,
           first_invested: dict, data_audit: dict, coverage: dict, training_log: list[dict]) -> dict:
    benchmark_prices = {
        name: panel[name].dropna().astype(float)
        for name in ("SPY", "QQQ")
    }
    benchmarks = base.benchmark_nav(benchmark_prices)
    periods = {
        "2013_2014": (date(2013, 1, 1), date(2014, 12, 31)),
        "2015_2018": (date(2015, 1, 1), date(2018, 12, 31)),
        "2019_2020": (date(2019, 1, 1), date(2020, 12, 31)),
        "previously_exposed_2021_2024": (date(2021, 1, 1), DATA_END),
    }
    results, curves = {}, {}
    for model, signal_targets in targets.items():
        results[model] = {}
        curves[model] = {}
        for fee in FEES_BPS:
            nav, audit = base.simulate(calendar, panel, signal_targets, int(fee))
            invested = date.fromisoformat(audit["first_invested_session"]) if audit.get("first_invested_session") else None
            name = f"{fee}bp_per_side"
            results[model][name] = {"simulation_audit": audit, "periods": {}}
            for period, (start, end) in periods.items():
                results[model][name]["periods"][period] = {
                    "strategy": base.performance(nav, start, end, invested),
                    "aligned_vs_SPY": base.aligned_performance(nav, benchmarks["SPY"], start, end, invested),
                    "aligned_vs_QQQ": base.aligned_performance(nav, benchmarks["QQQ"], start, end, invested),
                }
            full_start = invested or date(2010, 1, 1)
            results[model][name]["full_diagnostic"] = {
                "strategy": base.performance(nav, full_start, DATA_END, invested),
                "aligned_vs_SPY": base.aligned_performance(nav, benchmarks["SPY"], full_start, DATA_END, invested),
                "aligned_vs_QQQ": base.aligned_performance(nav, benchmarks["QQQ"], full_start, DATA_END, invested),
            }
            if fee == 5:
                curves[model] = {day.isoformat(): float(value) for day, value in nav.items()}
            first_invested[model] = invested.isoformat() if invested else None
    return {
        "models": results,
        "curves_5bp": curves,
        "benchmarks": {name: {day.isoformat(): float(value) for day, value in series.items()} for name, series in benchmarks.items()},
        "first_invested_session": first_invested,
        "data_audit": data_audit,
        "feature_coverage": coverage,
        "training_log": training_log,
    }


def _write_chart(curves: dict) -> None:
    lean_packages = ROOT / ".venv-lean" / "Lib" / "site-packages"
    if lean_packages.exists():
        sys.path.append(str(lean_packages))
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib import font_manager

    font_path = Path(r"C:\Windows\Fonts\msyh.ttc")
    if font_path.exists():
        plt.rcParams["font.family"] = font_manager.FontProperties(fname=str(font_path)).get_name()
    fig, ax = plt.subplots(figsize=(12, 6), dpi=150)
    invested_days = [date.fromisoformat(value) for value in curves["first_invested_session"].values() if value]
    chart_start = max(invested_days)
    labels = {
        "expanding_ridge": "扩展窗口岭回归",
        "equal_rank_baseline": "等权因子基线",
        "SPY": "SPY 持有",
        "QQQ": "QQQ 持有",
    }
    for model, values in curves["curves_5bp"].items():
        points = sorted((date.fromisoformat(day), value) for day, value in values.items())
        start_index = next(index for index, (day, _value) in enumerate(points) if day >= chart_start)
        base_value = points[max(0, start_index - 1)][1]
        visible = points[max(0, start_index - 1):]
        ax.plot([day for day, _ in visible], [value / base_value for _, value in visible], label=labels[model])
    for name, values in curves["benchmarks"].items():
        points = sorted((date.fromisoformat(day), value) for day, value in values.items())
        start_index = next(index for index, (day, _value) in enumerate(points) if day >= chart_start)
        base_value = points[max(0, start_index - 1)][1]
        visible = points[max(0, start_index - 1):]
        ax.plot([day for day, _ in visible], [value / base_value for _, value in visible], linestyle="--", label=labels[name])
    ax.set_title("V50 扩展窗口策略与基准（共同前瞻区间）")
    ax.set_ylabel("累计净值（区间起点 = 1）")
    ax.grid(True, alpha=0.25)
    ax.legend()
    fig.tight_layout()
    fig.savefig(CHART)
    plt.close(fig)


def main() -> None:
    print("读取历史行情、点时成分和 SEC 财报……", flush=True)
    calendar, panel, _benchmarks, _no_trade, price_audit = base.load_prices(DATA_END)
    signal_days = _signal_days(calendar)
    memberships, membership_audit = base.load_memberships(signal_days)
    cik_map, map_audit = base.load_cik_map(signal_days)
    metrics, sec_audit = base.load_sec_metrics(cik_map, signal_days)
    frames, feature_coverage = _features_by_month(calendar, panel, signal_days, memberships, cik_map, metrics)
    labels, label_ends, label_coverage = _labels_by_month(calendar, panel, frames)
    targets, training_log = _build_targets(calendar, frames, labels, label_ends)
    first_invested = {}
    results = _score(
        calendar, panel, targets, first_invested,
        {**price_audit, "point_in_time_membership": membership_audit,
         "point_in_time_cik_map": map_audit, "sec_companyfacts": sec_audit},
        {"features": feature_coverage, "labels": label_coverage}, training_log,
    )
    results.update({
        "version": PROTOCOL["version"],
        "protocol": PROTOCOL,
        "source_snapshot_sha256": {
            name: base.digest(base.DATA_DIR / name)
            for name in ("prices.parquet", "membership_intervals.parquet", "no_trade_days.csv")
        },
        "no_lookahead_audits": {
            "membership": "各信号日按历史成分起止区间筛选",
            "fundamentals": "SEC filed < signal_date 且 period end <= signal_date",
            "momentum": "使用信号日及之前的复权收盘价，跳过最近21个交易日",
            "labels": "每个信号月的前瞻收益仅在实际退出收盘日后进入训练；当前信号日只使用 label_end <= signal_date 的样本",
            "execution": "月末收盘形成信号，下一交易日收盘执行",
        },
        "limitations": [
            "历史多个区间已被项目既有研究查看；2021—2024是已暴露诊断，不是独立留出。",
            "历史成分和 SEC 映射并不覆盖全部退市证券；缺少标签出口报价的证券不参与该月标签，可能引入退市样本偏差。",
            "复权行情为混合历史档案；收益含行情档案的复权调整，不代表精确可成交价。",
            "本实验只用于比较预先固定的扩展岭回归与等权因子基线，不按结果调参，不接入实盘或嘉信下单。",
        ],
        "acceptance": {"fresh_holdout": False, "net_cagr_strictly_over_50_percent": False,
                       "beats_spy_and_qqq_on_unexposed_holdout": False, "passed": False},
    })
    OUTPUT.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    _write_chart(results)
    print(json.dumps({
        "output": str(OUTPUT), "chart": str(CHART),
        "created_signal_months": {name: len(target) for name, target in targets.items()},
        "first_invested_session": first_invested,
        "5bp_full_cagr": {name: results["models"][name]["5bp_per_side"]["full_diagnostic"]["strategy"].get("cagr") for name in targets},
        "acceptance": results["acceptance"],
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
