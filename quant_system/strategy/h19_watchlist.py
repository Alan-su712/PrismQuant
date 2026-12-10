"""H19 四柱学术因子月度选股观察清单生成器（零拟合、只读、绝不碰 holdout/）。

四柱公式严格沿用冻结的 H19（docs/research/H19_pit_four_pillar_factor_registration.md）：
  - 质量柱（Quality）：CFO/总资产、ROA、营业利润率
  - 成长柱（Growth/SUE）：TTM 营收同比、单季盈利惊喜 SUE
  - 动量柱（Momentum）：12M 残差 Alpha、52 周高点比、12M FIP 信息连续性
  - 安全柱（Safety）：低 252D Beta、低 252D 特质波动率、低 21D 最大单日涨幅
权重：成交额幂次 dvol^0.75，单票封顶 10%。

支持两种只读数据源：
  - pre2025：直接从 2024-12-31 封口的 PIT 标普 500 面板输出基线清单（离线瞬时）。
  - live：从嘉信只读拉取最新已收盘日线 + SEC EDGAR 免费公开 companyfacts XBRL 财报（本地缓存 7 天），
    在 60 只标普 500 高流动性核心成分股上生成最新月度前向观察清单（绝不读取 holdout/，绝不下任何单）。
"""

from __future__ import annotations

import json
import math
import os
import tempfile
import time
import urllib.request
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Sequence

import numpy as np

from quant_system.altdata.sec_8k_reader import USER_AGENT, resolve_ticker_cik
from quant_system.calendar import ET
from quant_system.data.bars import Bar, filter_closed_daily_bars
from quant_system.paths import H19_WATCHLIST_PATH, SEC_FACTS_CACHE_DIR
from quant_system.strategy.indicators import rank_normalize_cs

FEATURE_NAMES: tuple[str, ...] = (
    "ret_1m", "ret_3m", "ret_6m_1m", "ret_12m_1m", "mom_accel",
    "fip_12m", "high_52w", "vol_21d", "vol_63d", "vol_252d",
    "vol_ratio", "max_ret_21d", "skew_63d", "beta_252d", "ivol_252d",
    "res_alpha_12m", "log_dvol_60d", "dvol_ratio", "amihud_63d", "hl_range_21d",
)
FUND_FEATURE_NAMES: tuple[str, ...] = (
    "cfo_to_assets", "roa", "op_margin", "rev_growth", "sue_q", "fcf_to_assets",
)
ALL_26_FEATURES: tuple[str, ...] = FEATURE_NAMES + FUND_FEATURE_NAMES
_IDX = {name: idx for idx, name in enumerate(ALL_26_FEATURES)}
QUALITY_IDX = (_IDX["cfo_to_assets"], _IDX["roa"], _IDX["op_margin"])
GROWTH_IDX = (_IDX["rev_growth"], _IDX["sue_q"])
MOMENTUM_IDX = (_IDX["res_alpha_12m"], _IDX["high_52w"], _IDX["fip_12m"])
SAFETY_NEG_IDX = (_IDX["beta_252d"], _IDX["ivol_252d"], _IDX["max_ret_21d"])

_TAG_ALIASES: dict[str, tuple[str, ...]] = {
    "revenue": (
        "RevenueFromContractWithCustomerExcludingAssessedTax",
        "Revenues",
        "SalesRevenueNet",
        "RevenueFromContractWithCustomerIncludingAssessedTax",
        "SalesRevenueGoodsNet",
    ),
    "operating_income": ("OperatingIncomeLoss",),
    "net_income": ("NetIncomeLoss", "ProfitLoss"),
    "operating_cash_flow": (
        "NetCashProvidedByUsedInOperatingActivities",
        "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations",
    ),
    "capex": (
        "PaymentsToAcquirePropertyPlantAndEquipment",
        "PaymentsToAcquireProductiveAssets",
    ),
    "gross_profit": ("GrossProfit",),
    "assets": ("Assets",),
}


@dataclass(frozen=True)
class FourPillarParams:
    top_k: int = 20
    keep_rank: int = 35
    dvol_power: float = 0.75
    weight_cap: float = 0.10
    equal_weight: bool = False
    include_safety: bool = True


def score_four_pillars(X_26: np.ndarray, include_safety: bool = True) -> np.ndarray:
    """对 26 特征截面秩矩阵（[-0.5, +0.5]）做四柱等权打分，零拟合参数。"""
    if len(X_26) == 0:
        return np.zeros(0, dtype=float)
    p_qual = X_26[:, QUALITY_IDX].mean(axis=1)
    p_grow = X_26[:, GROWTH_IDX].mean(axis=1)
    p_mom = X_26[:, MOMENTUM_IDX].mean(axis=1)
    if not include_safety:
        return (p_qual + p_grow + p_mom) / 3.0
    p_safe = (-X_26[:, SAFETY_NEG_IDX]).mean(axis=1)
    return 0.25 * (p_qual + p_grow + p_mom + p_safe)


def power_dvol_weights(
    dvols: list[float] | np.ndarray,
    power: float = 0.75,
    cap: float = 0.15,
    equal_weight: bool = False,
) -> np.ndarray:
    """按成交额幂次加权并迭代封顶；equal_weight 时等权。"""
    v = np.asarray(dvols, dtype=float)
    n = len(v)
    if n == 0:
        return np.zeros(0)
    raw = np.ones(n) if equal_weight else np.power(np.maximum(v, 1.0), power)
    w = raw / raw.sum()
    capped = np.zeros(n, dtype=bool)
    for _ in range(n):
        over = (w > cap + 1e-12) & ~capped
        if not over.any():
            break
        capped |= over
        w[capped] = cap
        free = ~capped
        remaining = 1.0 - w[capped].sum()
        if free.any() and remaining > 0:
            w[free] = raw[free] / raw[free].sum() * remaining
        else:
            break
    return w


def _compute_stock_features(
    adj: np.ndarray,
    dollar_volume: np.ndarray,
    hl_range: np.ndarray,
    spy_col: int,
    member: np.ndarray,
    t: int,
    min_dollar_volume: float = 20_000_000.0,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    if t < 252:
        return np.zeros(0, dtype=int), np.zeros(0), np.zeros((0, len(FEATURE_NAMES)))
    a_full = np.asarray(adj, dtype=float)[: t + 1]
    dv_full = np.asarray(dollar_volume, dtype=float)[: t + 1]
    hl_full = np.asarray(hl_range, dtype=float)[: t + 1]

    spy_a = a_full[t - 252 : t + 1, spy_col]
    if not np.all(np.isfinite(spy_a) & (spy_a > 0)):
        return np.zeros(0, dtype=int), np.zeros(0), np.zeros((0, len(FEATURE_NAMES)))

    win_px = a_full[t - 252 : t + 1]
    valid_px = np.all(np.isfinite(win_px) & (win_px > 0), axis=0)
    with np.errstate(invalid="ignore"):
        dvol_60 = np.nanmedian(dv_full[t - 59 : t + 1], axis=0)
    cols = np.flatnonzero(
        np.asarray(member, dtype=bool) & valid_px & np.isfinite(dvol_60) & (dvol_60 >= min_dollar_volume)
    )
    if len(cols) == 0:
        return cols, np.zeros(0), np.zeros((0, len(FEATURE_NAMES)))

    a = win_px[:, cols]
    r = a[1:] / a[:-1] - 1.0
    r_spy = spy_a[1:] / spy_a[:-1] - 1.0

    ret_1m = a[252] / a[231] - 1.0
    ret_3m = a[252] / a[189] - 1.0
    ret_6m_1m = a[231] / a[126] - 1.0
    ret_12m_1m = a[231] / a[0] - 1.0
    mom_accel = ret_6m_1m - (a[126] / a[0] - 1.0)
    r_skip = r[:231]
    fip_12m = -np.sign(ret_12m_1m) * ((r_skip < 0).mean(axis=0) - (r_skip > 0).mean(axis=0))
    high_52w = a[252] / a[1:].max(axis=0)

    vol_21d = r[231:].std(axis=0, ddof=1)
    vol_63d = r[189:].std(axis=0, ddof=1)
    vol_252d = r.std(axis=0, ddof=1)
    vol_ratio = vol_21d / np.maximum(vol_252d, 1e-8)
    max_ret_21d = r[231:].max(axis=0)

    r63 = r[189:]
    mu63 = r63.mean(axis=0)
    sd63 = r63.std(axis=0, ddof=1)
    skew_63d = np.where(sd63 > 1e-10, (((r63 - mu63) ** 3).mean(axis=0)) / np.maximum(sd63, 1e-10) ** 3, 0.0)

    X_capm = np.column_stack([np.ones(len(r_spy)), r_spy])
    coef_full = np.linalg.lstsq(X_capm, r, rcond=None)[0]
    beta_252d = coef_full[1]
    ivol_252d = (r - X_capm @ coef_full).std(axis=0, ddof=2)

    coef_12 = np.linalg.lstsq(X_capm[:231], r_skip, rcond=None)[0]
    sig_12 = (r_skip - X_capm[:231] @ coef_12).std(axis=0, ddof=2)
    res_alpha_12m = np.where(sig_12 > 1e-8, coef_12[0] / np.maximum(sig_12, 1e-8), 0.0)

    dv60_elig = dvol_60[cols]
    with np.errstate(invalid="ignore"):
        dv21 = np.nanmedian(dv_full[t - 20 : t + 1, cols], axis=0)
        dv126 = np.nanmedian(dv_full[t - 125 : t + 1, cols], axis=0)
        dv_63_mat = dv_full[t - 62 : t + 1, cols]
        amihud_63d = np.nanmean(np.abs(r63) / np.where(dv_63_mat > 1.0, dv_63_mat, np.nan), axis=0)
        hl_21d = np.nanmean(hl_full[t - 20 : t + 1, cols], axis=0)

    log_dvol_60d = np.log(np.maximum(dv60_elig, 1.0))
    dvol_ratio = dv21 / np.maximum(dv126, 1.0)
    raw = np.column_stack([
        ret_1m, ret_3m, ret_6m_1m, ret_12m_1m, mom_accel,
        fip_12m, high_52w, vol_21d, vol_63d, vol_252d,
        vol_ratio, max_ret_21d, skew_63d, beta_252d, ivol_252d,
        res_alpha_12m, log_dvol_60d, dvol_ratio, amihud_63d, hl_21d,
    ])
    return cols, dv60_elig, rank_normalize_cs(raw)


def _best_observations(facts: dict, aliases: tuple[str, ...], unit: str = "USD") -> list[dict]:
    selected = {}
    for tag in aliases:
        units = (facts.get(tag) or {}).get("units") or {}
        for row in units.get(unit) or []:
            try:
                end = date.fromisoformat(row["end"])
                filed = date.fromisoformat(row["filed"])
                start = date.fromisoformat(row["start"]) if row.get("start") else None
                value = float(row["val"])
            except (KeyError, TypeError, ValueError):
                continue
            if not math.isfinite(value):
                continue
            form = str(row.get("form") or "")
            key = (start, end, filed, form)
            if key not in selected:
                selected[key] = {
                    "start": start, "end": end, "filed": filed,
                    "days": (end - start).days if start else 0, "form": form, "value": value,
                }
    return sorted(selected.values(), key=lambda row: (row["end"], row["filed"], row["form"]))


def _company_series(payload: dict) -> dict[str, list[dict]]:
    facts = (payload.get("facts") or {}).get("us-gaap") or {}
    return {key: _best_observations(facts, aliases) for key, aliases in _TAG_ALIASES.items()}


def _periods(rows: list[dict]) -> tuple[list[dict], list[dict], list[dict]]:
    annual, ytd, instant = [], [], []
    for row in rows:
        form = row["form"]
        if row["start"] is None:
            instant.append(row)
        elif (form.startswith("10-K") or form in {"20-F", "40-F"}) and 320 <= row["days"] <= 410:
            annual.append(row)
        elif form.startswith("10-Q") and 35 <= row["days"] <= 305:
            ytd.append(row)
    return annual, ytd, instant


def _latest_by_end(rows: list[dict], as_of: date) -> dict[date, dict]:
    latest = {}
    for row in rows:
        if row["filed"] < as_of and row["end"] <= as_of:
            current = latest.get(row["end"])
            if current is None or row["filed"] > current["filed"]:
                latest[row["end"]] = row
    return latest


def _latest_instant_row(rows: list[dict], as_of: date) -> dict | None:
    _, _, instant = _periods(rows)
    available = [row for row in instant if row["filed"] < as_of and row["end"] <= as_of]
    return max(available, key=lambda row: (row["end"], row["filed"])) if available else None


def _ttm(rows: list[dict], as_of: date) -> tuple[float | None, date | None, list[dict]]:
    annual_rows, ytd_rows, _ = _periods(rows)
    annual = _latest_by_end(annual_rows, as_of)
    ytd = [row for row in ytd_rows if row["filed"] < as_of and row["end"] <= as_of]
    if not annual:
        return None, None, []
    latest_annual = max(annual.values(), key=lambda row: row["end"])
    if not ytd:
        return latest_annual["value"], latest_annual["end"], [latest_annual]
    latest_ytd_end = max(row["end"] for row in ytd)
    latest_ytd = max((row for row in ytd if row["end"] == latest_ytd_end), key=lambda row: (row["days"], row["filed"]))
    if latest_annual["end"] >= latest_ytd["end"]:
        return latest_annual["value"], latest_annual["end"], [latest_annual]
    annual_matches = [row for row in annual.values() if abs((latest_ytd["start"] - row["end"]).days) <= 14]
    prior_ytd = [
        row for row in ytd
        if row["end"] < latest_ytd["end"]
        and abs((latest_ytd["end"] - row["end"]).days - 365) <= 21
        and abs((latest_ytd["start"] - row["start"]).days - 365) <= 21
        and abs(latest_ytd["days"] - row["days"]) <= 21
    ]
    if not annual_matches or not prior_ytd:
        return latest_annual["value"], latest_annual["end"], [latest_annual]
    annual_match = max(annual_matches, key=lambda row: row["end"])
    prior_match = max(prior_ytd, key=lambda row: (row["filed"], -abs((latest_ytd["end"] - row["end"]).days - 365)))
    value = annual_match["value"] + latest_ytd["value"] - prior_match["value"]
    return (value, latest_ytd["end"], [annual_match, latest_ytd, prior_match]) if math.isfinite(value) else (None, None, [])


def _ttm_growth(rows: list[dict], as_of: date) -> float | None:
    current, current_end, _ = _ttm(rows, as_of)
    prior, prior_end, _ = _ttm(rows, as_of - timedelta(days=365))
    if current is not None and prior is not None and prior > 0 and current_end and prior_end and abs((current_end - prior_end).days - 365) <= 45:
        return current / prior - 1.0
    annual, _, _ = _periods(rows)
    ordered = sorted(_latest_by_end(annual, as_of).values(), key=lambda row: row["end"])
    if len(ordered) < 2 or ordered[-2]["value"] <= 0:
        return None
    return ordered[-1]["value"] / ordered[-2]["value"] - 1.0


def _extract_6_pit_fundamentals(
    series: dict[str, list[dict]],
    as_of: date,
    max_filing_age_days: int = 457,
    max_q_filing_age_days: int = 135,
) -> np.ndarray:
    out = np.full(len(FUND_FEATURE_NAMES), np.nan, dtype=float)
    if not series:
        return out
    assets_row = _latest_instant_row(series.get("assets") or [], as_of)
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
        val, _end, rows = _ttm(series.get(key) or [], as_of)
        if val is None or not rows or any(not (r["filed"] < as_of and r["end"] <= as_of) for r in rows):
            return None
        if (as_of - max(r["filed"] for r in rows)).days > max_filing_age_days:
            return None
        v = float(val)
        return v if math.isfinite(v) else None

    cfo, ni, oi, rev, capex = (
        _safe_ttm("operating_cash_flow"),
        _safe_ttm("net_income"),
        _safe_ttm("operating_income"),
        _safe_ttm("revenue"),
        _safe_ttm("capex"),
    )
    if math.isfinite(assets) and assets > 0:
        if cfo is not None:
            out[0] = cfo / assets
            out[5] = (cfo - max(0.0, capex)) / assets if capex is not None else (cfo / assets)
        if ni is not None:
            out[1] = ni / assets
    if oi is not None and rev is not None and rev > 0:
        out[2] = oi / rev
    rg = _ttm_growth(series.get("revenue") or [], as_of)
    if rg is not None and math.isfinite(float(rg)):
        out[3] = float(rg)
    if math.isfinite(assets) and assets > 0:
        q_all = [
            r for r in (series.get("net_income") or [])
            if r.get("start") is not None and r["filed"] < as_of and r["end"] <= as_of and 70 <= (r["end"] - r["start"]).days <= 115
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

SEC_COMPANYFACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json"

# 60 只跨行业标普 500 高流动性核心成分股（覆盖全部主要板块，且包含常见科技/半导体持仓便于对照）
LIVE_H19_SP500_CORE: tuple[str, ...] = (
    # 科技与半导体 (16)
    "AAPL", "MSFT", "NVDA", "AVGO", "ORCL", "AMD", "MU", "INTC",
    "CRM", "ADBE", "CSCO", "QCOM", "TXN", "AMAT", "KLAC", "NOW",
    # 通信服务 (5)
    "GOOGL", "META", "NFLX", "TMUS", "DIS",
    # 可选消费 (6)
    "AMZN", "TSLA", "HD", "MCD", "BKNG", "TJX",
    # 金融 (9)
    "JPM", "V", "MA", "BAC", "WFC", "GS", "BLK", "PGR", "SPGI",
    # 医疗健康 (8)
    "LLY", "UNH", "JNJ", "ABBV", "MRK", "TMO", "ABT", "ISRG",
    # 工业 (7)
    "GE", "CAT", "RTX", "HON", "UNP", "ETN", "UBER",
    # 必选消费 (5)
    "WMT", "COST", "PG", "KO", "PEP",
    # 能源 / 公用事业 / 材料 (4)
    "XOM", "CVX", "NEE", "LIN",
)


def _atomic_write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, prefix="h19-", suffix=".tmp", delete=False
        ) as fh:
            tmp = Path(fh.name)
            fh.write(json.dumps(payload, ensure_ascii=False, indent=2))
        os.replace(tmp, path)
    except OSError:
        if tmp is not None:
            tmp.unlink(missing_ok=True)
        raise


def fetch_sec_companyfacts(
    symbol: str,
    *,
    cache_dir: Path = SEC_FACTS_CACHE_DIR,
    ttl_days: int = 7,
) -> dict | None:
    """只读抓取并本地缓存 SEC EDGAR 免费公开 companyfacts XBRL JSON。"""
    cik = resolve_ticker_cik(symbol)
    if not cik:
        return None
    cache_dir.mkdir(parents=True, exist_ok=True)
    cache_file = cache_dir / f"CIK{cik}.json"
    if cache_file.is_file():
        age_s = time.time() - cache_file.stat().st_mtime
        if age_s <= ttl_days * 86400:
            try:
                return json.loads(cache_file.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                pass
    url = SEC_COMPANYFACTS_URL.format(cik=cik)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        from quant_system.venues.base import open_url_live

        with open_url_live(req, timeout=20) as resp:
            raw_bytes = resp.read()
        data = json.loads(raw_bytes.decode("utf-8"))
    except Exception:  # noqa: BLE001
        if cache_file.is_file():
            try:
                return json.loads(cache_file.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                return None
        return None
    try:
        cache_file.write_bytes(raw_bytes)
    except OSError:
        pass
    time.sleep(0.15)  # 严格遵守 SEC EDGAR <= 10 req/s 礼貌限速
    return data if isinstance(data, dict) else None


def rank_four_pillar_cross_section(
    tickers: Sequence[str],
    X_26: np.ndarray,
    dvols: np.ndarray,
    last_closes: np.ndarray,
    *,
    top_k: int = 20,
    power: float = 0.75,
    cap: float = 0.10,
    include_safety: bool = True,
) -> tuple[list[dict], dict[str, dict]]:
    """按冻结 H19 四柱公式排序并生成 Top-K 权重与全池排名映射。"""
    n = len(tickers)
    if n == 0 or len(X_26) == 0:
        return [], {}

    scores = score_four_pillars(X_26, include_safety=include_safety)
    p_qual = X_26[:, QUALITY_IDX].mean(axis=1)
    p_grow = X_26[:, GROWTH_IDX].mean(axis=1)
    p_mom = X_26[:, MOMENTUM_IDX].mean(axis=1)
    p_safe = (-X_26[:, SAFETY_NEG_IDX]).mean(axis=1)

    order = sorted(range(n), key=lambda i: (-float(scores[i]), -float(dvols[i]), str(tickers[i])))

    all_ranks: dict[str, dict] = {}
    for rank_idx, i in enumerate(order, start=1):
        sym = str(tickers[i]).upper()
        all_ranks[sym] = {
            "rank": rank_idx,
            "total": n,
            "symbol": sym,
            "score": round(float(scores[i]), 4),
            "quality": round(float(p_qual[i]), 4),
            "growth": round(float(p_grow[i]), 4),
            "momentum": round(float(p_mom[i]), 4),
            "safety": round(float(p_safe[i]), 4),
            "dvol_musd": round(float(dvols[i]) / 1e6, 1),
            "last_close": round(float(last_closes[i]), 2) if math.isfinite(float(last_closes[i])) else None,
        }

    k = min(max(1, int(top_k)), n)
    top_indices = order[:k]
    w_arr = power_dvol_weights([float(dvols[i]) for i in top_indices], power=power, cap=cap, equal_weight=False)
    holdings: list[dict] = []
    for rank_idx, (i, w) in enumerate(zip(top_indices, w_arr), start=1):
        sym = str(tickers[i]).upper()
        row = dict(all_ranks[sym])
        row["rank"] = rank_idx
        row["weight_pct"] = round(float(w) * 100.0, 2)
        holdings.append(row)
    return holdings, all_ranks


def generate_h19_watchlist_pre2025(
    *,
    top_k: int = 20,
    save_path: Path | None = H19_WATCHLIST_PATH,
) -> dict:
    """读取已封口或已有 H19 基线观察清单；离线研究面板已从主干剥离，统一优先返回已有快照。"""
    if save_path is not None and save_path.is_file():
        try:
            cached = json.loads(save_path.read_text(encoding="utf-8"))
            if isinstance(cached, dict) and cached.get("holdings"):
                return cached
        except (OSError, json.JSONDecodeError):
            pass
    report = {
        "source": "pre2025_baseline",
        "as_of": "2024-12-31",
        "generated_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "universe_size": len(LIVE_H19_SP500_CORE),
        "n_eligible": 0,
        "n_sec_matched": 0,
        "top_k": int(top_k),
        "formula": "H19 四柱学术因子等权综合（质量 + 成长/SUE + 风险调整动量 + 低风险安全），dvol^0.75 封顶 10%",
        "note": "离线 PIT 重算归档脚本已从主干瘦身清理，请使用 generate_h19_watchlist_live 读取实时 SEC + 嘉信清单。",
        "holdings": [],
        "universe_ranks": {},
    }
    if save_path is not None:
        _atomic_write_json(save_path, report)
    return report


def generate_h19_watchlist_live(
    *,
    symbols: Sequence[str] | None = None,
    top_k: int = 20,
    min_dollar_volume: float = 20_000_000.0,
    save_path: Path | None = H19_WATCHLIST_PATH,
    fetch_bars_fn: Callable[[str, datetime, datetime], list[Bar]] | None = None,
    fetch_facts_fn: Callable[[str], dict | None] | None = None,
    now: datetime | None = None,
) -> dict:
    """用嘉信最新已收盘日线 + SEC EDGAR 免费公开财报生成实时月度 H19 前向观察清单（绝不碰 holdout/）。"""
    ref_now = now or datetime.now(timezone.utc)
    as_of_et = ref_now.astimezone(ET).date()
    start_dt = ref_now - timedelta(days=430)

    if fetch_bars_fn is None:
        from quant_system.broker.schwab_client import SchwabClient

        schwab = SchwabClient()
        fetch_bars = lambda sym, s, e: schwab.daily_bars(sym, start=s, end=e)
    else:
        fetch_bars = fetch_bars_fn

    fetch_facts = fetch_facts_fn or fetch_sec_companyfacts

    raw_syms = [str(s).strip().upper() for s in (symbols or LIVE_H19_SP500_CORE) if str(s).strip()]
    dedup_syms = list(dict.fromkeys(s for s in raw_syms if s != "SPY"))

    # 1. 拉取 SPY 基准日线，建立统一已收盘交易日历
    spy_bars = filter_closed_daily_bars(fetch_bars("SPY", start_dt, ref_now), ref_now)
    if len(spy_bars) < 253:
        raise RuntimeError(f"SPY 已收盘日线不足 253 根（实际 {len(spy_bars)} 根），无法计算 H19 12 个月特征")
    spy_by_day = {b.timestamp.astimezone(ET).date(): b for b in spy_bars}
    dates = sorted(spy_by_day.keys())
    date_to_idx = {d: i for i, d in enumerate(dates)}
    n_days = len(dates)

    all_tickers = ["SPY"] + dedup_syms
    n_cols = len(all_tickers)
    adj = np.full((n_days, n_cols), np.nan, dtype=float)
    dvol = np.full((n_days, n_cols), np.nan, dtype=float)
    hl_range = np.full((n_days, n_cols), np.nan, dtype=float)

    for i, d in enumerate(dates):
        b = spy_by_day[d]
        adj[i, 0] = b.close
        dvol[i, 0] = b.close * b.volume
        if b.close > 0 and b.high >= b.low > 0:
            hl_range[i, 0] = (b.high - b.low) / b.close

    errors: dict[str, str] = {}
    for col_idx, sym in enumerate(dedup_syms, start=1):
        try:
            bars = filter_closed_daily_bars(fetch_bars(sym, start_dt, ref_now), ref_now)
        except Exception as err:  # noqa: BLE001
            errors[sym] = f"行情拉取失败: {type(err).__name__}"
            continue
        for b in bars:
            idx = date_to_idx.get(b.timestamp.astimezone(ET).date())
            if idx is None or b.close <= 0:
                continue
            adj[idx, col_idx] = b.close
            dvol[idx, col_idx] = b.close * b.volume
            if b.high >= b.low > 0:
                hl_range[idx, col_idx] = (b.high - b.low) / b.close

    # 2. 用与 H19 100% 一致的 _compute_stock_features 计算 20 项价量/风险截面秩特征
    member_mask = np.ones(n_cols, dtype=bool)
    member_mask[0] = False  # 排除基准 SPY
    t_last = n_days - 1
    cols, dv60_elig, X_20 = _compute_stock_features(
        adj, dvol, hl_range, spy_col=0, member=member_mask, t=t_last, min_dollar_volume=min_dollar_volume,
    )
    elig_tickers = [all_tickers[int(c)] for c in cols]
    last_closes = np.asarray([adj[t_last, int(c)] for c in cols], dtype=float)

    # 3. 抓取 SEC EDGAR 免费公开 XBRL 基本面并提取与 H19 完全一致的 6 项基本面特征
    f_raw = np.full((len(cols), len(FUND_FEATURE_NAMES)), np.nan, dtype=float)
    n_sec_matched = 0
    for i, sym in enumerate(elig_tickers):
        payload = fetch_facts(sym)
        if not payload:
            continue
        series = _company_series(payload)
        vec = _extract_6_pit_fundamentals(series, dates[t_last])
        if np.any(np.isfinite(vec)):
            n_sec_matched += 1
        f_raw[i] = vec
    X_26 = np.hstack([X_20, rank_normalize_cs(f_raw)]) if len(cols) > 0 else np.zeros((0, 26))

    params = FourPillarParams(top_k=top_k)
    holdings, all_ranks = rank_four_pillar_cross_section(
        elig_tickers, X_26, dv60_elig, last_closes,
        top_k=params.top_k, power=params.dvol_power, cap=params.weight_cap, include_safety=params.include_safety,
    )
    report = {
        "source": "live_schwab_sec",
        "as_of": dates[t_last].isoformat(),
        "as_of_et_run_date": as_of_et.isoformat(),
        "generated_utc": ref_now.astimezone(timezone.utc).isoformat(timespec="seconds"),
        "universe_size": len(dedup_syms),
        "n_eligible": len(elig_tickers),
        "n_sec_matched": n_sec_matched,
        "n_errors": len(errors),
        "top_k": len(holdings),
        "formula": "H19 四柱学术因子等权综合（质量 + 成长/SUE + 风险调整动量 + 低风险安全），dvol^0.75 封顶 10%",
        "note": "由嘉信实时已收盘日线 + SEC EDGAR 公开财报实时计算，绝不碰 holdout/，仅作月度前向观察清单，绝不自动下单。",
        "holdings": holdings,
        "universe_ranks": all_ranks,
    }
    if save_path is not None:
        _atomic_write_json(save_path, report)
    return report


def format_h19_watchlist_summary(report: dict, highlight_symbols: Sequence[str] = ()) -> str:
    """将 H19 月度观察清单格式化为易读中文摘要（含中文公司简称）。"""
    from quant_system.symbol_names import cn_name

    lines = [
        f"=== H19 四柱学术因子月度选股清单 ({report.get('source')}) ===",
        f"截面日期：{report.get('as_of')} ｜ 合格标的：{report.get('n_eligible')}/{report.get('universe_size')} ｜ SEC财报匹配：{report.get('n_sec_matched')}",
        f"声明：{report.get('note')}",
        "",
        f"{'排名':>4}  {'标的':<6} {'中文简称':<10} {'建议权重':>8}  {'综合分':>7}  {'质量':>7}  {'成长':>7}  {'动量':>7}  {'安全':>7}  {'现价':>8}",
        "-" * 90,
    ]
    for h in report.get("holdings") or []:
        px = f"${h['last_close']:.2f}" if h.get("last_close") is not None else "-"
        nm = cn_name(h["symbol"]) or "-"
        lines.append(
            f"{h['rank']:>4}  {h['symbol']:<6} {nm:<10} {h['weight_pct']:>7.2f}%  "
            f"{h['score']:>+7.3f}  {h['quality']:>+7.3f}  {h['growth']:>+7.3f}  "
            f"{h['momentum']:>+7.3f}  {h['safety']:>+7.3f}  {px:>8}"
        )
    hi = [str(s).strip().upper() for s in highlight_symbols if str(s).strip()]
    ranks = report.get("universe_ranks") or {}
    found = [ranks[s] for s in hi if s in ranks]
    if found:
        lines += ["", "--- 你当前实盘持仓在 H19 四柱体系中的打分排名 ---"]
        for r in sorted(found, key=lambda x: x["rank"]):
            nm = cn_name(r["symbol"])
            label = f"{r['symbol']}({nm})" if nm else r["symbol"]
            lines.append(
                f"  {label:<16} 第 {r['rank']:>2}/{r['total']} 名 ｜ 综合 {r['score']:+.3f} "
                f"(质量 {r['quality']:+.2f} / 成长 {r['growth']:+.2f} / 动量 {r['momentum']:+.2f} / 安全 {r['safety']:+.2f})"
            )
    return "\n".join(lines)
