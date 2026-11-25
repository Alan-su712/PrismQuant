"""严格因果的 26 特征组合面板（20 价量/风险特征 + 6 点时 SEC 基本面特征）与指数衰减样本加权。

会计数据严格 filed < as_of 且 end <= as_of；训练样本严格清洗 label_end_idx <= decision_t。
"""

from __future__ import annotations

import math
import pickle
from datetime import date
from pathlib import Path

import numpy as np

from quant_system.backtest.pit_momentum_audit import Market
from quant_system.backtest.pit_quality_compounders_audit import CikInfo, resolve_cik_pit
from quant_system.strategy.pit_ml_features import (
    FEATURE_NAMES,
    build_ml_panel,
    rank_normalize_cs,
)
from quant_system.strategy.pit_quality_compounders import _fm

FUND_FEATURE_NAMES: tuple[str, ...] = (
    "cfo_to_assets", "roa", "op_margin", "rev_growth", "sue_q", "fcf_to_assets",
)
ALL_26_FEATURES: tuple[str, ...] = FEATURE_NAMES + FUND_FEATURE_NAMES


def extract_6_pit_fundamentals(
    series: dict[str, list[dict]],
    as_of: date,
    max_filing_age_days: int = 457,
    max_q_filing_age_days: int = 135,
) -> np.ndarray:
    """提取 6 项严格点时 SEC 基本面特征；缺失项留 NaN 供截面中位数 0.0 填充。"""
    out = np.full(len(FUND_FEATURE_NAMES), np.nan, dtype=float)
    if not series:
        return out
    fm = _fm()

    assets_row = fm._latest_instant_row(series.get("assets") or [], as_of)
    assets = float("nan")
    if (
        assets_row is not None
        and assets_row["filed"] < as_of
        and assets_row["end"] <= as_of
        and (as_of - assets_row["filed"]).days <= max_filing_age_days
        and math.isfinite(float(assets_row["value"]))
        and float(assets_row["value"]) > 0
    ):
        assets = float(assets_row["value"])

    def _safe_ttm(key: str) -> float | None:
        val, _end, rows = fm._ttm(series.get(key) or [], as_of)
        if val is None or not rows:
            return None
        if any(not (r["filed"] < as_of and r["end"] <= as_of) for r in rows):
            return None
        if (as_of - max(r["filed"] for r in rows)).days > max_filing_age_days:
            return None
        v = float(val)
        return v if math.isfinite(v) else None

    cfo = _safe_ttm("operating_cash_flow")
    ni = _safe_ttm("net_income")
    oi = _safe_ttm("operating_income")
    rev = _safe_ttm("revenue")
    capex = _safe_ttm("capex")

    if math.isfinite(assets) and assets > 0:
        if cfo is not None:
            out[0] = cfo / assets
            out[5] = (cfo - max(0.0, capex)) / assets if capex is not None else (cfo / assets)
        if ni is not None:
            out[1] = ni / assets

    if oi is not None and rev is not None and rev > 0:
        out[2] = oi / rev

    rg = fm._ttm_growth(series.get("revenue") or [], as_of)
    if rg is not None and math.isfinite(float(rg)):
        out[3] = float(rg)

    # 单季 SUE
    if math.isfinite(assets) and assets > 0:
        q_all = [
            r for r in (series.get("net_income") or [])
            if r.get("start") is not None
            and r["filed"] < as_of
            and r["end"] <= as_of
            and 70 <= (r["end"] - r["start"]).days <= 115
        ]
        if len(q_all) >= 2:
            by_end: dict[date, dict] = {}
            for r in q_all:
                cur = by_end.get(r["end"])
                if cur is None or r["filed"] > cur["filed"]:
                    by_end[r["end"]] = r
            quarters = sorted(by_end.values(), key=lambda r: r["end"], reverse=True)
            q0 = quarters[0]
            if (as_of - q0["filed"]).days <= max_q_filing_age_days:
                prior = [r for r in quarters[1:] if 320 <= (q0["end"] - r["end"]).days <= 410]
                if prior:
                    q4 = min(prior, key=lambda r: abs((q0["end"] - r["end"]).days - 365))
                    val = (float(q0["value"]) - float(q4["value"])) / assets
                    if math.isfinite(val):
                        out[4] = val
    return out


def build_combined_ml_panel(
    mkt: Market,
    ret: np.ndarray,
    hl_range: np.ndarray,
    horizon_months: int = 3,
    min_dollar_volume: float = 20_000_000.0,
    cache_path: Path | None = None,
) -> list[dict]:
    """构建 26 特征组合面板（20 价量 + 6 SEC 点时基本面），每个 CIK 只解析一次。"""
    if cache_path is not None and cache_path.is_file():
        with cache_path.open("rb") as fh:
            return pickle.load(fh)
    from data_layer.prices import normalize_symbol
    from data_layer.store import Store, symbol_cik_spans

    base_panel = build_ml_panel(
        mkt, ret, hl_range, horizon_months=horizon_months, min_dollar_volume=min_dollar_volume
    )
    spans = symbol_cik_spans()
    store = Store("v2")
    info = CikInfo(store)
    for m in base_panel:
        t = m["t"]
        day = mkt.dates[t].date()
        cols = m["cols"]
        if len(cols) == 0:
            m["X"] = np.zeros((0, len(ALL_26_FEATURES)))
            continue
        f_raw = np.full((len(cols), len(FUND_FEATURE_NAMES)), np.nan, dtype=float)
        if day >= date(2009, 1, 1):
            for i, col in enumerate(cols):
                sym = normalize_symbol(mkt.tickers[int(col)])
                cik = resolve_cik_pit(info, spans, sym, day)
                if cik is None:
                    continue
                series, _ = info.get(cik)
                f_raw[i] = extract_6_pit_fundamentals(series, day)
        f_norm = rank_normalize_cs(f_raw)
        m["X"] = np.hstack([m["X"], f_norm])
    if cache_path is not None:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        with cache_path.open("wb") as fh:
            pickle.dump(base_panel, fh)
    return base_panel


def collect_weighted_purged_training(
    panel: list[dict],
    decision_t: int,
    half_life_months: float | None = 36.0,
    feature_slice: slice | None = None,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """严格标签清洗（label_end_idx <= decision_t）并返回指数衰减样本权重。"""
    chosen = [
        m for m in panel
        if m["y"] is not None
        and m["label_end_idx"] is not None
        and m["label_end_idx"] <= decision_t
        and len(m["cols"]) > 0
    ]
    if not chosen:
        return np.zeros((0, len(ALL_26_FEATURES))), np.zeros(0), np.zeros(0)
    Xs, ys, ws = [], [], []
    for m in chosen:
        xm = m["X"][:, feature_slice] if feature_slice is not None else m["X"]
        ym = m["y"]
        age_m = max(0.0, (decision_t - int(m["label_end_idx"])) / 21.0)
        w_val = 1.0 if half_life_months is None else (0.5 ** (age_m / half_life_months))
        Xs.append(xm)
        ys.append(ym)
        ws.append(np.full(len(ym), w_val, dtype=float))
    return np.vstack(Xs), np.concatenate(ys), np.concatenate(ws)
