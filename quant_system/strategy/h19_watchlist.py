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
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Sequence

import numpy as np

from quant_system.altdata.sec_8k_reader import USER_AGENT, resolve_ticker_cik
from quant_system.calendar import ET
from quant_system.data.bars import Bar, filter_closed_daily_bars
from quant_system.paths import H19_WATCHLIST_PATH, SEC_FACTS_CACHE_DIR
from quant_system.strategy.pit_four_pillar import (
    GROWTH_IDX,
    MOMENTUM_IDX,
    QUALITY_IDX,
    SAFETY_NEG_IDX,
    FourPillarParams,
    score_four_pillars,
)
from quant_system.strategy.pit_megacap_trend import power_dvol_weights
from quant_system.strategy.pit_ml_features import compute_stock_features, rank_normalize_cs
from quant_system.strategy.pit_ml_fund_features import (
    FUND_FEATURE_NAMES,
    build_combined_ml_panel,
    extract_6_pit_fundamentals,
)
from quant_system.strategy.pit_quality_compounders import _fm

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
    """离线从封口在 2024-12-31 的 PIT 标普 500 面板生成 H19 基线观察清单（绝不碰 holdout/）。"""
    from quant_system.backtest.pit_ml_quintile_cls_audit import PANEL_CACHE_3M
    from quant_system.backtest.pit_momentum_audit import build_returns
    from quant_system.strategy.pit_ml_features import load_ml_market

    params = FourPillarParams(top_k=top_k)
    mkt, _qqq_col, hl_range = load_ml_market()
    ret = build_returns(mkt, 0.0)
    panel = build_combined_ml_panel(mkt, ret, hl_range, horizon_months=3, cache_path=PANEL_CACHE_3M)
    last_m = panel[-1]
    t = int(last_m["t"])
    cols = last_m["cols"]
    tickers = [mkt.tickers[int(c)] for c in cols]
    dvols = np.asarray(last_m["dvols"], dtype=float)
    last_closes = np.asarray([mkt.adj[t, int(c)] for c in cols], dtype=float)

    holdings, all_ranks = rank_four_pillar_cross_section(
        tickers, last_m["X"], dvols, last_closes,
        top_k=params.top_k, power=params.dvol_power, cap=params.weight_cap, include_safety=params.include_safety,
    )
    report = {
        "source": "pre2025_baseline",
        "as_of": mkt.dates[t].date().isoformat(),
        "generated_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "universe_size": len(tickers),
        "n_eligible": len(tickers),
        "n_sec_matched": len(tickers),
        "top_k": len(holdings),
        "formula": "H19 四柱学术因子等权综合（质量 + 成长/SUE + 风险调整动量 + 低风险安全），dvol^0.75 封顶 10%",
        "note": "基于 2024-12-31 封口 PIT 标普 500 基线生成，仅供对照参考，绝不碰 holdout/，绝不自动下单。",
        "holdings": holdings,
        "universe_ranks": all_ranks,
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

    # 2. 用与 H19 100% 一致的 compute_stock_features 计算 20 项价量/风险截面秩特征
    member_mask = np.ones(n_cols, dtype=bool)
    member_mask[0] = False  # 排除基准 SPY
    t_last = n_days - 1
    cols, dv60_elig, X_20 = compute_stock_features(
        adj, dvol, hl_range, spy_col=0, member=member_mask, t=t_last, min_dollar_volume=min_dollar_volume,
    )
    elig_tickers = [all_tickers[int(c)] for c in cols]
    last_closes = np.asarray([adj[t_last, int(c)] for c in cols], dtype=float)

    # 3. 抓取 SEC EDGAR 免费公开 XBRL 基本面并提取与 H19 完全一致的 6 项基本面特征
    f_raw = np.full((len(cols), len(FUND_FEATURE_NAMES)), np.nan, dtype=float)
    fm = _fm()
    n_sec_matched = 0
    for i, sym in enumerate(elig_tickers):
        payload = fetch_facts(sym)
        if not payload:
            continue
        series = fm._company_series(payload)
        vec = extract_6_pit_fundamentals(series, dates[t_last])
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
