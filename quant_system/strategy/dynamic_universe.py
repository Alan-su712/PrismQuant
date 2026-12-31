"""无后视镜月度动态滚动选池引擎（Zero-Hindsight Rolling Top-20 Universe）。

核心目标：彻底拔除固定 20 只当代 AI 明星股（ALPHA_STOCK_UNIVERSE）的「后视镜幸存者偏差」。
核心机制：
  1. 跨行业无偏母池（BROAD_CROSS_SECTOR_POOL）：覆盖科技半导体、软件云计算、互联网消费电子、
     金融银行保险、医疗医药、高端工业国防、消费与能源电力全部美股核心板块（70+ 高流动性龙头）。
  2. 严格因果横截面筛选 `rank_causal_dynamic_universe(as_of_date)`：
     - 严格仅使用 `< as_of_date` 的已收盘日线（零未来函数）；
     - 近 63 日中位美元成交额流动性门槛 + 股价 >= $10 过滤；
     - 四维风险调整 + 信息连续性评分：
       `0.40 * Z(63D Mom/Vol) + 0.30 * Z(126D Mom/Vol) + 0.30 * Z(FIP 63D) - 0.25 * Z(63D CrashGap)`；
     - 行业集中度约束（单板块最多 6 只），确保主线轮动切换时组合天然跟随而非死守单一赛道。
  3. 历史 Point-in-Time 回测日程 `build_pit_monthly_universe_schedule`：
     - 严格从 `data_clean/pre2025/prices.parquet`（<= 2024-12-31，绝不触碰 holdout/）按历史每年末
       前高流动性个股构建无前视母池，并按月严格因果重排生成历史每月 Top-20。
  4. 平滑换池保护：已持仓标的自然保留于有效监控集合中直至触发正常止盈/止损出场。
"""

from __future__ import annotations

import json
import math
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

import numpy as np

from quant_system.calendar import ET
from quant_system.data.bars import Bar
from quant_system.io_utils import atomic_write_json
from quant_system.paths import CACHE_DIR, DYNAMIC_UNIVERSE_PATH, H19_WATCHLIST_PATH, ROOT
from quant_system.strategy.alpha_stock_swing import ALPHA_BENCHMARK_SYMBOL, ALPHA_STOCK_UNIVERSE

# re-exports restored after lint autofix

PRE2025_PRICES_PATH = ROOT / "data_clean" / "pre2025" / "prices.parquet"
BT_BAR_CACHE_DIR = CACHE_DIR / "alpha_bt_bars"

SECTOR_BY_SYMBOL: dict[str, str] = {
    # Semis & Hardware
    "NVDA": "Semis & Hardware",
    "AVGO": "Semis & Hardware",
    "AMD": "Semis & Hardware",
    "MU": "Semis & Hardware",
    "TSM": "Semis & Hardware",
    "ARM": "Semis & Hardware",
    "ANET": "Semis & Hardware",
    "LRCX": "Semis & Hardware",
    "KLAC": "Semis & Hardware",
    "AMAT": "Semis & Hardware",
    "QCOM": "Semis & Hardware",
    "TXN": "Semis & Hardware",
    "INTC": "Semis & Hardware",
    "MRVL": "Semis & Hardware",
    # Software & Cloud
    "MSFT": "Software & Cloud",
    "ORCL": "Software & Cloud",
    "CRM": "Software & Cloud",
    "ADBE": "Software & Cloud",
    "NOW": "Software & Cloud",
    "CSCO": "Software & Cloud",
    "PANW": "Software & Cloud",
    "CRWD": "Software & Cloud",
    "PLTR": "Software & Cloud",
    "APP": "Software & Cloud",
    # Internet & Consumer Tech
    "AAPL": "Internet & Tech",
    "GOOGL": "Internet & Tech",
    "META": "Internet & Tech",
    "AMZN": "Internet & Tech",
    "NFLX": "Internet & Tech",
    "TSLA": "Internet & Tech",
    "TMUS": "Internet & Tech",
    "DIS": "Internet & Tech",
    "BKNG": "Internet & Tech",
    # Financials
    "JPM": "Financials",
    "V": "Financials",
    "MA": "Financials",
    "BAC": "Financials",
    "WFC": "Financials",
    "GS": "Financials",
    "BLK": "Financials",
    "PGR": "Financials",
    "SPGI": "Financials",
    "COIN": "Financials",
    # Healthcare
    "LLY": "Healthcare",
    "UNH": "Healthcare",
    "JNJ": "Healthcare",
    "ABBV": "Healthcare",
    "MRK": "Healthcare",
    "TMO": "Healthcare",
    "ABT": "Healthcare",
    "ISRG": "Healthcare",
    "REGN": "Healthcare",
    "VRTX": "Healthcare",
    # Industrials & Aerospace
    "GE": "Industrials",
    "GEV": "Industrials",
    "CAT": "Industrials",
    "RTX": "Industrials",
    "HON": "Industrials",
    "UNP": "Industrials",
    "ETN": "Industrials",
    "PH": "Industrials",
    "DE": "Industrials",
    "LMT": "Industrials",
    "UBER": "Industrials",
    # Consumer, Energy & Power
    "HD": "Consumer & Energy",
    "MCD": "Consumer & Energy",
    "TJX": "Consumer & Energy",
    "WMT": "Consumer & Energy",
    "COST": "Consumer & Energy",
    "PG": "Consumer & Energy",
    "KO": "Consumer & Energy",
    "PEP": "Consumer & Energy",
    "XOM": "Consumer & Energy",
    "CVX": "Consumer & Energy",
    "COP": "Consumer & Energy",
    "NEE": "Consumer & Energy",
    "CEG": "Consumer & Energy",
    "VST": "Consumer & Energy",
    "LIN": "Consumer & Energy",
}

BROAD_CROSS_SECTOR_POOL: tuple[str, ...] = tuple(SECTOR_BY_SYMBOL.keys())

# 回测全市场因果筛选时排除指数/债券/商品/行业 ETF，确保池内为真实个股
_EXCLUDED_ETFS: frozenset[str] = frozenset({
    "SPY", "QQQ", "QQQM", "IWM", "DIA", "IVV", "VOO", "VTI", "VEA", "VWO", "EFA", "EEM",
    "TLT", "IEF", "SHY", "BIL", "SGOV", "AGG", "BND", "LQD", "HYG", "TIP", "GLD", "SLV",
    "GDX", "USO", "UNG", "DBC", "XLK", "XLF", "XLE", "XLV", "XLI", "XLP", "XLY", "XLU",
    "XLB", "XLRE", "XLC", "SMH", "SOXX", "IBB", "XBI", "KRE", "ITB", "XRT", "XOP", "ARKK",
    "TQQQ", "SQQQ", "QLD", "SOXL", "SOXS", "SPXL", "SPXS", "UVXY", "VXX", "VNQ", "RSP",
})

# 默认均衡兜底跨板块代表池（仅当完全离线且没有任何本地行情缓存时用作零报错兜底）
BALANCED_SECTOR_FALLBACK_20: tuple[str, ...] = (
    "NVDA", "AVGO", "MSFT", "ORCL", "PANW",
    "AAPL", "GOOGL", "AMZN", "META",
    "JPM", "GS", "V",
    "LLY", "UNH", "ISRG",
    "GE", "ETN", "CAT",
    "WMT", "XOM",
)


def _robust_z_scores(values: Sequence[float]) -> list[float]:
    arr = np.asarray(values, dtype=float)
    n = len(arr)
    if n <= 1:
        return [0.0] * n
    med = float(np.median(arr))
    mad = float(np.median(np.abs(arr - med))) * 1.4826
    std = float(np.std(arr, ddof=1))
    scale = mad if mad > 1e-8 else (std if std > 1e-8 else 1.0)
    z = np.clip((arr - med) / scale, -3.0, 3.0)
    return [float(x) if math.isfinite(float(x)) else 0.0 for x in z]


def rank_causal_dynamic_universe(
    bars_by_sym: Mapping[str, Sequence[Bar]],
    candidate_pool: Sequence[str],
    as_of_date: date,
    *,
    top_k: int = 20,
    min_history: int = 126,
    max_per_sector: int = 6,
) -> list[dict[str, Any]]:
    """严格因果横截面选池：在 as_of_date 当日仅使用 `< as_of_date` 的已收盘日线排序选 Top-K。"""
    if top_k <= 0:
        return []
    raw_metrics: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw_sym in candidate_pool:
        sym = str(raw_sym or "").strip().upper()
        if not sym or sym in seen or sym in _EXCLUDED_ETFS:
            continue
        seen.add(sym)
        src_bars = bars_by_sym.get(sym)
        if not src_bars:
            continue
        # 同一交易日只能贡献一个样本。缺少修订可用时间时，不猜测冲突版本。
        by_day: dict[date, Bar] = {}
        for bar in src_bars:
            if bar.timestamp.tzinfo is None or bar.symbol.strip().upper() != sym:
                continue
            day = bar.timestamp.astimezone(ET).date()
            if day >= as_of_date:
                continue
            if day in by_day and by_day[day] != bar:
                by_day.clear()
                break
            by_day[day] = bar
        if len(by_day) < max(22, int(min_history)):
            continue
        closed = [by_day[day] for day in sorted(by_day)]
        last_close = float(closed[-1].close)
        if not math.isfinite(last_close) or last_close < 10.0:
            continue

        tail_len = min(len(closed), 127)
        tail = closed[-tail_len:]
        closes = np.asarray([float(b.close) for b in tail], dtype=float)
        vols = np.asarray([max(0.0, float(b.volume)) for b in tail[-min(63, len(tail)):]], dtype=float)
        if np.any(closes <= 0.0) or not np.all(np.isfinite(closes)):
            continue

        dvol_63 = float(np.median(closes[-len(vols):] * vols)) if len(vols) > 0 else 0.0
        n63 = min(63, len(closes) - 1)
        ret_63 = float(closes[-1] / closes[-1 - n63] - 1.0)
        dr_63 = closes[-n63:] / closes[-1 - n63 : -1] - 1.0
        vol_63 = max(float(np.std(dr_63, ddof=1)) * math.sqrt(252.0) if len(dr_63) > 1 else 0.25, 0.18)
        mom63_ir = ret_63 / vol_63

        n126 = min(126, len(closes) - 1)
        ret_126 = float(closes[-1] / closes[-1 - n126] - 1.0)
        dr_126 = closes[-n126:] / closes[-1 - n126 : -1] - 1.0
        vol_126 = max(float(np.std(dr_126, ddof=1)) * math.sqrt(252.0) if len(dr_126) > 1 else 0.25, 0.18)
        mom126_ir = ret_126 / vol_126

        # 纯多头有向 Frog-in-the-Pan (基于 Da, Gurun, Warachka 2014 适配纯多头选股)：
        # 正收益股按上涨连贯性落于 [0, +1]（稳步慢牛最高、急涨跳空次之）；
        # 负收益股一律负向惩罚落于 [-1, 0)（连贯阴跌最低，彻底消除 (-1)*(-1)=+1 符号误用）。
        pos_frac = float(np.mean(dr_63 > 0.0)) if len(dr_63) > 0 else 0.5
        neg_frac = float(np.mean(dr_63 < 0.0)) if len(dr_63) > 0 else 0.5
        if ret_63 > 0.0:
            fip_63 = max(0.0, 0.5 * (1.0 + (pos_frac - neg_frac)))
        elif ret_63 < 0.0:
            fip_63 = -max(0.0, 0.5 * (1.0 + (neg_frac - pos_frac)))
        else:
            fip_63 = 0.5 * (pos_frac - neg_frac)

        min_ret_63 = float(np.min(dr_63)) if len(dr_63) > 0 else 0.0
        crash_gap_pen = max(0.0, -min_ret_63 - 0.08)

        raw_metrics.append({
            "symbol": sym,
            "sector": SECTOR_BY_SYMBOL.get(sym, "Market Broad"),
            "last_bar_date": closed[-1].timestamp.astimezone(ET).date().isoformat(),
            "last_close": round(last_close, 2),
            "median_dvol_m": round(dvol_63 / 1e6, 2),
            "_dvol": dvol_63,
            "ret_63d": ret_63,
            "ret_126d": ret_126,
            "mom63_ir": mom63_ir,
            "mom126_ir": mom126_ir,
            "fip_63d": fip_63,
            "crash_gap_pen": crash_gap_pen,
        })

    if not raw_metrics:
        return []

    # 流动性硬过滤：当母池足够大时淘汰成交额垫底 25%
    eligible = raw_metrics
    if len(raw_metrics) > top_k + 4:
        dvols = np.asarray([m["_dvol"] for m in raw_metrics], dtype=float)
        if float(np.max(dvols)) > 0.0:
            q25 = float(np.quantile(dvols, 0.25))
            filtered = [m for m in raw_metrics if m["_dvol"] >= q25]
            if len(filtered) >= top_k:
                eligible = filtered

    z_m63 = _robust_z_scores([m["mom63_ir"] for m in eligible])
    z_m126 = _robust_z_scores([m["mom126_ir"] for m in eligible])
    z_fip = _robust_z_scores([m["fip_63d"] for m in eligible])
    z_crash = _robust_z_scores([m["crash_gap_pen"] for m in eligible])

    scored: list[dict[str, Any]] = []
    for idx, m in enumerate(eligible):
        comp = 0.40 * z_m63[idx] + 0.30 * z_m126[idx] + 0.30 * z_fip[idx] - 0.25 * z_crash[idx]
        scored.append({
            "symbol": m["symbol"],
            "sector": m["sector"],
            "score": round(float(comp), 4),
            "ret_63d": round(float(m["ret_63d"]), 4),
            "ret_126d": round(float(m["ret_126d"]), 4),
            "fip_63d": round(float(m["fip_63d"]), 4),
            "median_dvol_m": m["median_dvol_m"],
            "last_close": m["last_close"],
            "last_bar_date": m["last_bar_date"],
            "_dvol": m["_dvol"],
        })

    scored.sort(key=lambda r: (-r["score"], -r["_dvol"], r["symbol"]))

    # 两阶段选取：第一轮尊重板块上限避免单一赛道集中过拟合，不足 top_k 时第二轮顺位补全
    chosen: list[dict[str, Any]] = []
    chosen_syms: set[str] = set()
    sec_counts: dict[str, int] = {}
    cap = max(1, int(max_per_sector))
    for item in scored:
        sec = item["sector"]
        if sec_counts.get(sec, 0) >= cap:
            continue
        chosen.append(item)
        chosen_syms.add(item["symbol"])
        sec_counts[sec] = sec_counts.get(sec, 0) + 1
        if len(chosen) >= top_k:
            break

    if len(chosen) < top_k:
        for item in scored:
            if item["symbol"] in chosen_syms:
                continue
            chosen.append(item)
            chosen_syms.add(item["symbol"])
            if len(chosen) >= top_k:
                break

    for item in chosen:
        item.pop("_dvol", None)
    return chosen


def build_pit_monthly_universe_schedule(
    parquet_path: Path | None = None,
    *,
    start_date: date = date(2018, 1, 2),
    end_date: date = date(2024, 12, 31),
    top_k: int = 20,
    extra_load_symbols: Sequence[str] = ALPHA_STOCK_UNIVERSE,
) -> tuple[dict[str, tuple[str, ...]], dict[str, list[Bar]], dict[str, Any]]:
    """从 data_clean/pre2025/prices.parquet 严格因果构建历史每月动态滚动 Top-20 标的日程。

    绝不触碰 holdout/：加载前强制校验 parquet max(date) <= 2024-12-31。
    每年年初仅凭前一年已收盘成交额确定全市场前 85 只高流动性候选母池并集，
    再由 `rank_causal_dynamic_universe` 在每月首个交易日仅用 `< d_first` 日线计算当月 Top-20。
    """
    import duckdb

    from quant_system.data.pit_guard import ensure_parquet_max

    target = Path(parquet_path or PRE2025_PRICES_PATH)
    ensure_parquet_max(target, "date", date(2024, 12, 31))

    load_start = date(max(2005, start_date.year - 2), 1, 1)
    con = duckdb.connect()
    try:
        yearly_pools: dict[int, tuple[str, ...]] = {}
        union_syms: list[str] = []
        seen_u: set[str] = set()
        excluded_list = sorted(_EXCLUDED_ETFS)
        for yr in range(start_date.year, end_date.year + 1):
            prev_start = date(yr - 1, 1, 1)
            prev_end = date(yr - 1, 12, 31)
            top_yr = con.execute(
                """
                SELECT ticker, median(close * volume) AS dvol
                FROM read_parquet(?)
                WHERE CAST(date AS DATE) BETWEEN ? AND ?
                  AND close >= 10.0
                  AND ticker NOT IN (SELECT unnest(?))
                GROUP BY 1
                HAVING count(*) >= 200
                ORDER BY dvol DESC
                LIMIT 85
                """,
                [str(target), prev_start, prev_end, excluded_list],
            ).fetchall()
            yr_tickers = tuple(str(r[0]).strip().upper() for r in top_yr if r and r[0])
            yearly_pools[yr] = yr_tickers
            for s in yr_tickers:
                if s not in seen_u:
                    seen_u.add(s)
                    union_syms.append(s)

        for s in (ALPHA_BENCHMARK_SYMBOL, "SPY", *extra_load_symbols):
            su = str(s or "").strip().upper()
            if su and su not in seen_u:
                seen_u.add(su)
                union_syms.append(su)

        df = con.execute(
            """
            SELECT CAST(date AS DATE) AS d, ticker, open, high, low, close, adj_close, volume
            FROM read_parquet(?)
            WHERE CAST(date AS DATE) BETWEEN ? AND ?
              AND ticker IN (SELECT unnest(?))
            ORDER BY ticker, d
            """,
            [str(target), load_start, end_date, union_syms],
        ).df()
    finally:
        con.close()

    bars_by_sym: dict[str, list[Bar]] = {}
    for sym, grp in df.groupby("ticker"):
        s_name = str(sym).strip().upper()
        parsed: list[Bar] = []
        for r in grp.itertuples(index=False):
            c_raw = float(r.close)
            o_raw = float(r.open)
            h_raw = float(r.high)
            l_raw = float(r.low)
            v_raw = float(r.volume)
            adj = float(r.adj_close) if (r.adj_close is not None and math.isfinite(float(r.adj_close)) and float(r.adj_close) > 0.0) else c_raw
            if c_raw <= 0.0 or o_raw <= 0.0 or h_raw < l_raw or l_raw <= 0.0 or adj <= 0.0:
                continue
            ratio = adj / c_raw
            d_val = r.d.date() if hasattr(r.d, "date") else r.d
            ts = datetime(d_val.year, d_val.month, d_val.day, 21, 0, tzinfo=timezone.utc)
            # 保持名义成交额与原价一致，价格严格与复权收盘齐平
            adj_vol = max(0.0, v_raw / ratio) if ratio > 1e-6 else max(0.0, v_raw)
            parsed.append(
                Bar(
                    s_name,
                    ts,
                    o_raw * ratio,
                    h_raw * ratio,
                    l_raw * ratio,
                    adj,
                    adj_vol,
                )
            )
        if parsed:
            bars_by_sym[s_name] = parsed

    bench_bars = bars_by_sym.get(ALPHA_BENCHMARK_SYMBOL) or bars_by_sym.get("SPY") or []
    bench_dates = [b.timestamp.astimezone(ET).date() for b in bench_bars if start_date <= b.timestamp.astimezone(ET).date() <= end_date]

    month_first_day: dict[str, date] = {}
    for d in bench_dates:
        ym = d.strftime("%Y-%m")
        if ym not in month_first_day:
            month_first_day[ym] = d

    schedule: dict[str, tuple[str, ...]] = {}
    turnover_rates: list[float] = []
    prev_set: set[str] | None = None
    all_selected: set[str] = set()
    latest_picks: list[dict[str, Any]] = []

    for ym in sorted(month_first_day.keys()):
        d_first = month_first_day[ym]
        cand_pool = yearly_pools.get(d_first.year, BROAD_CROSS_SECTOR_POOL)
        ranked = rank_causal_dynamic_universe(
            bars_by_sym,
            cand_pool,
            d_first,
            top_k=top_k,
            min_history=126,
            max_per_sector=6,
        )
        syms = tuple(item["symbol"] for item in ranked)
        if syms:
            schedule[ym] = syms
            all_selected.update(syms)
            latest_picks = ranked
            cur_set = set(syms)
            if prev_set is not None and len(cur_set) > 0:
                turnover_rates.append(1.0 - len(cur_set & prev_set) / len(cur_set))
            prev_set = cur_set

    meta = {
        "n_months": len(schedule),
        "n_unique_symbols_selected": len(all_selected),
        "avg_monthly_turnover_pct": round(float(np.mean(turnover_rates) * 100.0), 1) if turnover_rates else 0.0,
        "latest_month": max(schedule.keys()) if schedule else "",
        "latest_picks": latest_picks,
    }
    return schedule, bars_by_sym, meta


def _load_cached_parquet_bars_for_live(cache_dir: Path | None = None) -> dict[str, list[Bar]]:
    import pandas as pd

    target_dir = Path(cache_dir or BT_BAR_CACHE_DIR)
    if not target_dir.is_dir():
        return {}
    latest_by_sym: dict[str, Path] = {}
    for fp in sorted(target_dir.glob("*.parquet")):
        sym = fp.name.split("_")[0].strip().upper()
        if sym and fp.stat().st_size > 0:
            latest_by_sym[sym] = fp

    out: dict[str, list[Bar]] = {}
    for sym, fp in latest_by_sym.items():
        if sym in _EXCLUDED_ETFS:
            continue
        try:
            df = pd.read_parquet(fp)
        except Exception:  # noqa: BLE001
            continue
        if df.empty:
            continue
        parsed: list[Bar] = []
        for r in df.itertuples(index=False):
            try:
                d = date.fromisoformat(str(r.date)[:10])
                c = float(r.close)
                o = float(r.open)
                h = float(r.high)
                l_px = float(r.low)
                v = max(0.0, float(r.volume))
                if c <= 0 or o <= 0:
                    continue
                ts = datetime(d.year, d.month, d.day, 21, 0, tzinfo=timezone.utc)
                parsed.append(Bar(sym, ts, o, h, l_px, c, v))
            except Exception:  # noqa: BLE001
                continue
        if parsed:
            out[sym] = parsed
    return out


def resolve_active_dynamic_universe(
    *,
    as_of: datetime | None = None,
    held_symbols: Sequence[str] = (),
    bars_by_sym: Mapping[str, Sequence[Bar]] | None = None,
    cache_path: Path | None = None,
    bar_cache_dir: Path | None = None,
    h19_watchlist_path: Path | None = None,
    top_k: int = 20,
    force_refresh: bool = False,
) -> dict[str, Any]:
    """解析模拟盘当前月无后视镜动态滚动 Top-20 标的池并按月原子缓存。"""
    if as_of is not None and as_of.utcoffset() is None:
        raise ValueError("动态选池的决策时点必须带时区")
    now_et = (as_of or datetime.now(timezone.utc)).astimezone(ET)
    as_of_d = now_et.date()
    month_key = as_of_d.strftime("%Y-%m")
    eff_cache = Path(cache_path or DYNAMIC_UNIVERSE_PATH)
    clean_held = tuple(dict.fromkeys(str(s or "").strip().upper() for s in held_symbols if str(s or "").strip()))

    if not force_refresh and eff_cache.is_file():
        try:
            cached = json.loads(eff_cache.read_text(encoding="utf-8"))
            if isinstance(cached, dict) and cached.get("month_key") == month_key and cached.get("top_k") == top_k:
                selected_at = datetime.fromisoformat(str(cached.get("selected_at", "")))
                if (selected_at.tzinfo is None or selected_at > now_et
                        or selected_at.astimezone(ET).date().isoformat() != cached.get("as_of_date")
                        or selected_at.astimezone(ET).strftime("%Y-%m") != month_key):
                    raise ValueError("换池缓存时点不适用")
                sel = tuple(str(s).strip().upper() for s in (cached.get("selected_symbols") or []) if str(s).strip())
                if sel:
                    eff = tuple(dict.fromkeys([*sel, *clean_held]))
                    return {
                        **cached,
                        "selected_symbols": list(sel),
                        "effective_universe": list(eff),
                        "held_retained": [s for s in clean_held if s not in set(sel)],
                        "cached": True,
                    }
        except (OSError, ValueError):
            pass

    source_bars = dict(bars_by_sym) if bars_by_sym is not None else _load_cached_parquet_bars_for_live(bar_cache_dir)
    pool_cands = list(dict.fromkeys([*BROAD_CROSS_SECTOR_POOL, *source_bars.keys()]))
    ranked = rank_causal_dynamic_universe(
        source_bars,
        pool_cands,
        as_of_d,
        top_k=top_k,
        min_history=90,
        max_per_sector=6,
    )

    selected: list[str] = [item["symbol"] for item in ranked]
    source_tag = "causal_bar_cache"

    # 若本地日线缓存仅覆盖部分股票，优先从 H19 前向观察清单或跨行业代表池顺位补满 Top-K
    if len(selected) < top_k:
        h19_p = Path(h19_watchlist_path or H19_WATCHLIST_PATH)
        if h19_p.is_file():
            try:
                h19_data = json.loads(h19_p.read_text(encoding="utf-8"))
                if not isinstance(h19_data, dict):
                    raise ValueError("观察清单格式无效")
                generated = datetime.fromisoformat(str(h19_data.get("generated_utc", "")))
                if (generated.tzinfo is None or generated > now_et
                        or date.fromisoformat(str(h19_data.get("as_of", ""))) >= as_of_d):
                    raise ValueError("观察清单在决策时尚不可用")
                for row in (h19_data.get("top20") or h19_data.get("holdings") or []):
                    sym = str(row.get("symbol") or "").strip().upper() if isinstance(row, dict) else str(row).strip().upper()
                    if sym and sym not in selected and sym not in _EXCLUDED_ETFS:
                        selected.append(sym)
                        ranked.append({
                            "symbol": sym,
                            "sector": SECTOR_BY_SYMBOL.get(sym, "S&P 500 Core"),
                            "score": 0.0,
                            "ret_63d": 0.0,
                            "ret_126d": 0.0,
                            "fip_63d": 0.0,
                            "median_dvol_m": 0.0,
                            "source": "h19_complement",
                        })
                    if len(selected) >= top_k:
                        break
            except (OSError, ValueError):
                pass
        if not ranked:
            source_tag = "balanced_cross_sector_seed"
        else:
            source_tag = "hybrid_bar_cache_plus_sector_seed"
        for sym in BALANCED_SECTOR_FALLBACK_20:
            if len(selected) >= top_k:
                break
            if sym not in selected:
                selected.append(sym)
                ranked.append({
                    "symbol": sym,
                    "sector": SECTOR_BY_SYMBOL.get(sym, "S&P 500 Core"),
                    "score": 0.0,
                    "ret_63d": 0.0,
                    "ret_126d": 0.0,
                    "fip_63d": 0.0,
                    "median_dvol_m": 0.0,
                    "source": "balanced_seed",
                })

    selected = selected[:top_k]
    sector_dist: dict[str, int] = {}
    for sym in selected:
        sec = SECTOR_BY_SYMBOL.get(sym, "Market Broad")
        sector_dist[sec] = sector_dist.get(sec, 0) + 1

    payload = {
        "month_key": month_key,
        "as_of_date": as_of_d.isoformat(),
        "selected_at": now_et.isoformat(),
        "top_k": top_k,
        "selection_rule": "Zero-Hindsight Causal Rolling Top-20 (63D/126D Risk-Adj Mom + FIP - CrashGap)",
        "source": source_tag,
        "selected_symbols": selected,
        "picks": ranked[:top_k],
        "sector_counts": sector_dist,
        "candidate_pool_size": len(BROAD_CROSS_SECTOR_POOL),
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    try:
        atomic_write_json(eff_cache, payload, indent=2)
    except OSError:
        pass

    eff_uni = list(dict.fromkeys([*selected, *clean_held]))
    return {
        **payload,
        "effective_universe": eff_uni,
        "held_retained": [s for s in clean_held if s not in set(selected)],
        "cached": False,
    }
