"""将 WIKI 历史日线与嘉信日线拼接后，运行固定版财务动量回测。"""

from __future__ import annotations

import csv
import io
import json
import math
import sys
import zipfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

import numpy as np

ROOT = Path(__file__).resolve().parents[3]
RESEARCH = ROOT / "research"
EXPERIMENT = Path(__file__).resolve().parent
WIKI_ARCHIVE = RESEARCH / "data" / "nasdaq_wiki" / "WIKI_PRICES_1996_2018.zip"
SCHWAB_DAILY = ROOT / "data_clean" / "pre2025" / "schwab_all_stocks" / "daily"
UNIVERSE_FILE = ROOT / "data_clean" / "pre2025" / "schwab_all_stocks" / "current_stock_universe.csv"
BENCHMARK_DIR = RESEARCH / "data" / "nasdaq_wiki" / "benchmarks"
SP500_FILE = BENCHMARK_DIR / "sp500_daily.json"
NASDAQ100_FILE = BENCHMARK_DIR / "nasdaq100_daily.txt"
OUTPUT = EXPERIMENT / "result.json"
REVIEW_FILE = EXPERIMENT / "deepseek_review.md"

sys.path.insert(0, str(RESEARCH))
sys.path.insert(0, str(ROOT / "console"))

import fundamental_momentum_backtest_v32 as model
import us_largecap_model as base


def _number(value: str | None, default: float | None = None) -> float | None:
    try:
        result = float(value) if value is not None and value.strip() else default
    except ValueError:
        return default
    return result if result is None or math.isfinite(result) else default


def _download_snapshot(url: str, path: Path) -> bytes:
    if path.exists():
        modified = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
        if datetime.now(timezone.utc) - modified < timedelta(hours=24):
            return path.read_bytes()
    request = Request(url, headers={"User-Agent": "Mozilla/5.0 (compatible; AIQuantAxis/1.0 research)"})
    try:
        with urlopen(request, timeout=45) as response:
            payload = response.read()
    except (HTTPError, URLError, TimeoutError) as error:
        raise RuntimeError(f"长期基准数据下载失败：{type(error).__name__}") from None
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_suffix(path.suffix + ".part")
    partial.write_bytes(payload)
    partial.replace(path)
    return payload


def _historical_benchmarks() -> tuple[dict[str, list[dict]], dict]:
    period_start = int(datetime(1999, 1, 1, tzinfo=timezone.utc).timestamp())
    period_end = int(datetime.combine(
        datetime.now(timezone.utc).date() + timedelta(days=1), datetime.min.time(), tzinfo=timezone.utc
    ).timestamp())
    sp500_url = (
        "https://query1.finance.yahoo.com/v8/finance/chart/%5EGSPC"
        f"?period1={period_start}&period2={period_end}&interval=1d"
    )
    ndx_url = "https://fred.stlouisfed.org/data/NASDAQ100"
    sp500_payload = _download_snapshot(sp500_url, SP500_FILE)
    ndx_payload = _download_snapshot(ndx_url, NASDAQ100_FILE)

    sp500_json = json.loads(sp500_payload)
    sp500_result = (sp500_json.get("chart", {}).get("result") or [None])[0]
    if not sp500_result:
        raise RuntimeError("标普 500 历史基准没有返回数据")
    timezone_name = sp500_result.get("meta", {}).get("exchangeTimezoneName") or "America/New_York"
    session_zone = ZoneInfo(timezone_name)
    timestamps = sp500_result.get("timestamp") or []
    quotes = (sp500_result.get("indicators", {}).get("quote") or [{}])[0]
    closes = quotes.get("close") or []
    sp500 = {}
    for timestamp, close in zip(timestamps, closes):
        value = _number(str(close)) if close is not None else None
        if value is not None and value > 0:
            day = datetime.fromtimestamp(timestamp, session_zone).date()
            sp500[day] = value

    ndx = {}
    for line in ndx_payload.decode("utf-8-sig").splitlines():
        candidate = line.strip().lstrip("#").strip()
        if "|" not in candidate:
            continue
        day_text, value_text = (part.strip() for part in candidate.split("|", 1))
        try:
            day = date.fromisoformat(day_text)
        except ValueError:
            continue
        value = _number(value_text)
        if value is not None and value > 0:
            ndx[day] = value

    common_dates = sorted(sp500.keys() & ndx.keys())
    freshness_cutoff = datetime.now(timezone.utc).date() - timedelta(days=7)
    if (not common_dates or common_dates[0] > date(1999, 1, 10)
            or common_dates[-1] < date(2018, 3, 27)
            or common_dates[-1] < freshness_cutoff):
        raise RuntimeError("标普 500 与纳斯达克 100 基准没有覆盖所需长期区间")

    def rows_for(series: dict[date, float], source: str) -> list[dict]:
        return [{
            "date": day,
            "open": series[day],
            "high": series[day],
            "low": series[day],
            "close": series[day],
            "volume": 0.0,
            "raw_close": series[day],
            "source": source,
        } for day in common_dates]

    audit = {
        "common_sessions": len(common_dates),
        "start": common_dates[0].isoformat(),
        "end": common_dates[-1].isoformat(),
        "series": {
            "SPY_internal_alias": {
                "display_name": "标普 500 价格指数",
                "provider": "Yahoo Finance",
                "source_symbol": "^GSPC",
                "return_basis": "价格指数，不含股息",
            },
            "QQQ_internal_alias": {
                "display_name": "纳斯达克 100 价格指数",
                "provider": "FRED；原始来源 Nasdaq, Inc.",
                "source_symbol": "NASDAQ100",
                "return_basis": "价格指数，不含股息",
            },
        },
        "snapshots": [str(SP500_FILE), str(NASDAQ100_FILE)],
    }
    return {
        "SPY": rows_for(sp500, "Yahoo Finance ^GSPC"),
        "QQQ": rows_for(ndx, "FRED NASDAQ100"),
    }, audit


def _actual_schwab_etf_comparison(calendar: list[date], adjustment_mode: str) -> dict:
    market = {
        symbol: _schwab_rows(symbol, symbol, adjustment_mode)
        for symbol in ("SPY", "QQQ")
    }
    opens, closes, _returns, _dollar_volumes, _audit, _breaks = model._market_prices(market, calendar, {})
    common = np.flatnonzero(
        np.isfinite(opens["SPY"]) & np.isfinite(closes["SPY"])
        & np.isfinite(opens["QQQ"]) & np.isfinite(closes["QQQ"])
    )
    if not len(common):
        return {"status": "unavailable", "reason": "嘉信 SPY/QQQ 没有共同日线区间"}

    first_index, last_index = int(common[0]), int(common[-1])
    etf_calendar = calendar[:last_index + 1]
    etf_opens = {symbol: values[:last_index + 1] for symbol, values in opens.items()}
    etf_closes = {symbol: values[:last_index + 1] for symbol, values in closes.items()}
    start, end = calendar[first_index], calendar[last_index]
    return {
        "status": "available",
        "source": "嘉信官方日线",
        "period": [start.isoformat(), end.isoformat()],
        "return_basis": "价格收益，不含股息再投资",
        "benchmarks": {
            symbol: {
                f"{bps}bp": model._benchmark_stats(
                    symbol, etf_calendar, etf_opens, etf_closes,
                    first_index, start, end, bps,
                )
                for bps in model.REBALANCE_COSTS_BPS
            }
            for symbol in ("SPY", "QQQ")
        },
    }


def _relabel_proxy_benchmarks(result: dict) -> dict:
    actual_etfs = result.pop("actual_schwab_etf_comparison", None)

    def visit(value):
        if isinstance(value, dict):
            renamed = {}
            for key, item in value.items():
                new_key = str(key)
                new_key = new_key.replace("SPY", "标普500价格指数").replace("QQQ", "纳斯达克100价格指数")
                new_key = new_key.replace("spy", "sp500_price_index").replace("qqq", "nasdaq100_price_index")
                renamed[new_key] = visit(item)
            return renamed
        if isinstance(value, list):
            return [visit(item) for item in value]
        if isinstance(value, str):
            return value.replace("SPY", "标普 500 价格指数").replace("QQQ", "纳斯达克 100 价格指数")
        return value

    result = visit(result)
    if actual_etfs is not None:
        result["actual_schwab_etf_comparison"] = actual_etfs
    return result


def _split_adjusted(rows: list[dict]) -> list[dict]:
    factor = 1.0
    adjusted = []
    for row in reversed(rows):
        price_factor = factor
        if price_factor <= 0:
            continue
        adjusted.append({
            "date": row["date"],
            "open": row["open"] * price_factor,
            "high": row["high"] * price_factor,
            "low": row["low"] * price_factor,
            "close": row["close"] * price_factor,
            "volume": row["volume"] / price_factor,
            "raw_close": row["close"],
            "source": "Nasdaq Data Link WIKI",
        })
        split_ratio = row["split_ratio"]
        if split_ratio > 0:
            factor /= split_ratio
    adjusted.reverse()
    return adjusted


def _read_cache_keys() -> dict[str, str]:
    result = {}
    with UNIVERSE_FILE.open("r", newline="", encoding="utf-8-sig") as handle:
        for row in csv.DictReader(handle):
            symbol = (row.get("symbol") or "").strip().upper()
            cache_key = (row.get("cache_key") or row.get("schwab_symbol") or symbol).strip().upper()
            if symbol and cache_key:
                result.setdefault(symbol, cache_key)
    return result


def _schwab_rows(symbol: str, cache_key: str, adjustment_mode: str) -> list[dict]:
    path = SCHWAB_DAILY / f"{cache_key.lower()}.csv"
    if not path.exists():
        return []
    rows = base._load_schwab_csv(path, symbol, adjustment_mode)
    factor_rows = base._factor_components(symbol)
    for row in rows:
        _price_factor, split_factor = base._factor_components_on(factor_rows, row["date"])
        split_factor = split_factor if split_factor > 0 else 1.0
        if adjustment_mode == "split_adjusted":
            row["volume"] /= split_factor
        row["raw_close"] = row["close"] / split_factor
        row["source"] = "嘉信官方行情"
    return rows


def _stitch_symbol(symbol: str, raw_rows: list[dict], cache_key: str,
                   adjustment_mode: str, audit: dict) -> list[dict]:
    wiki_rows = _split_adjusted(raw_rows)
    schwab_rows = _schwab_rows(symbol, cache_key, adjustment_mode)
    if not schwab_rows:
        audit["symbols_without_schwab_cache"] += 1
        return []

    schwab_by_date = {row["date"]: row for row in schwab_rows}
    anchor = next((row for row in reversed(wiki_rows) if row["date"] in schwab_by_date), None)
    if anchor is None:
        audit["symbols_without_overlap_anchor"] += 1
        return schwab_rows

    anchor_schwab = schwab_by_date[anchor["date"]]
    scale = anchor_schwab["close"] / anchor["close"] if anchor["close"] > 0 else math.nan
    if not math.isfinite(scale) or scale <= 0:
        audit["symbols_with_invalid_overlap_anchor"] += 1
        return schwab_rows

    stitched = []
    for row in wiki_rows:
        if row["date"] > anchor["date"]:
            break
        stitched.append({
            **row,
            "open": row["open"] * scale,
            "high": row["high"] * scale,
            "low": row["low"] * scale,
            "close": row["close"] * scale,
            "volume": row["volume"] / scale,
        })
    stitched.extend(row for row in schwab_rows if row["date"] > anchor["date"])
    audit["stitched_symbols"] += 1
    audit["wiki_rows_used"] += len(stitched) - sum(row["source"] == "嘉信官方行情" for row in stitched)
    audit["schwab_rows_used"] += sum(row["source"] == "嘉信官方行情" for row in stitched)
    audit["overlap_anchor_dates"].add(anchor["date"].isoformat())
    return stitched


def _load_market(selected_symbols: set[str], cache_keys: dict[str, str],
                 adjustment_mode: str) -> tuple[dict, dict]:
    if not WIKI_ARCHIVE.exists():
        raise RuntimeError("Nasdaq WIKI 历史行情压缩包不存在")
    audit = {
        "source": "Nasdaq Data Link WIKI/PRICES 与嘉信官方日线",
        "archive_bytes": WIKI_ARCHIVE.stat().st_size,
        "export_rows": 0,
        "export_symbols": 0,
        "export_date_start": None,
        "export_date_end": None,
        "missing_adjusted_close_rows": 0,
        "invalid_price_rows_skipped": 0,
        "split_events": 0,
        "matched_current_sec_symbols": 0,
        "symbols_requested_from_wiki": len(selected_symbols),
        "symbols_without_schwab_cache": 0,
        "symbols_without_overlap_anchor": 0,
        "symbols_with_invalid_overlap_anchor": 0,
        "stitched_symbols": 0,
        "wiki_rows_used": 0,
        "schwab_rows_used": 0,
        "overlap_anchor_dates": set(),
    }
    benchmarks, benchmark_audit = _historical_benchmarks()
    market = dict(benchmarks)
    source_counts = {"Nasdaq WIKI": 0, "嘉信官方行情": 0}
    previous_key = None
    current_symbol = None
    group = []

    def finish_group(symbol: str | None, raw_rows: list[dict]) -> None:
        if symbol not in selected_symbols or not raw_rows:
            return
        if symbol not in {"SPY", "QQQ"}:
            audit["matched_current_sec_symbols"] += 1
        rows = _stitch_symbol(symbol, raw_rows, cache_keys.get(symbol, symbol), adjustment_mode, audit)
        if rows:
            market[symbol] = rows
            for row in rows:
                key = "Nasdaq WIKI" if row["source"] == "Nasdaq Data Link WIKI" else "嘉信官方行情"
                source_counts[key] += 1

    with zipfile.ZipFile(WIKI_ARCHIVE) as archive:
        csv_name = next((name for name in archive.namelist() if name.lower().endswith(".csv")), None)
        if not csv_name:
            raise RuntimeError("WIKI 压缩包内缺少 CSV 行情表")
        with archive.open(csv_name) as stream:
            reader = csv.DictReader(io.TextIOWrapper(stream, encoding="utf-8-sig", newline=""))
            required = {"ticker", "date", "open", "high", "low", "close", "volume", "split_ratio"}
            if not required.issubset(set(reader.fieldnames or [])):
                raise RuntimeError("WIKI 行情字段与预期不符")

            for row in reader:
                audit["export_rows"] += 1
                if audit["export_rows"] % 5_000_000 == 0:
                    print(f"WIKI 已扫描 {audit['export_rows']} 行。", flush=True)
                symbol = (row.get("ticker") or "").strip().upper()
                date_text = (row.get("date") or "").strip()
                if not symbol or not date_text:
                    audit["invalid_price_rows_skipped"] += 1
                    continue
                key = (symbol, date_text)
                if previous_key is not None and key <= previous_key:
                    raise RuntimeError("WIKI 行情键未严格按代码和日期递增，无法安全拼接")
                previous_key = key
                audit["export_symbols"] += int(symbol != current_symbol)
                audit["export_date_start"] = min(audit["export_date_start"] or date_text, date_text)
                audit["export_date_end"] = max(audit["export_date_end"] or date_text, date_text)
                if symbol != current_symbol:
                    finish_group(current_symbol, group)
                    current_symbol = symbol
                    group = []
                if row.get("adj_close") is None or not row.get("adj_close", "").strip():
                    audit["missing_adjusted_close_rows"] += 1
                split_ratio = _number(row.get("split_ratio"), 1.0) or 1.0
                audit["split_events"] += int(split_ratio not in (0.0, 1.0))
                if symbol not in selected_symbols:
                    continue
                try:
                    bar_date = date.fromisoformat(date_text)
                    values = {name: _number(row.get(name)) for name in ("open", "high", "low", "close", "volume")}
                except ValueError:
                    audit["invalid_price_rows_skipped"] += 1
                    continue
                if any(values[name] is None for name in ("open", "high", "low", "close")):
                    audit["invalid_price_rows_skipped"] += 1
                    continue
                group.append({
                    "date": bar_date,
                    **values,
                    "volume": values["volume"] if values["volume"] is not None else 0.0,
                    "split_ratio": split_ratio if split_ratio > 0 else 1.0,
                })
            finish_group(current_symbol, group)

    audit["overlap_anchor_dates"] = sorted(audit["overlap_anchor_dates"])
    audit["long_history_benchmarks"] = benchmark_audit
    if "SPY" not in market or "QQQ" not in market:
        raise RuntimeError("长期标普 500 或纳斯达克 100 指数基准缺失")
    return market, {**source_counts, "audit": audit}


def _deepseek_review(result: dict) -> dict:
    import deepseek_service

    usage = deepseek_service.usage()
    safe_usage = {key: usage.get(key) for key in ("model", "capUsd", "spentUsd", "reservedUsd", "remainingUsd")}
    if not usage.get("configured") or usage.get("remainingUsd") is None or usage["remainingUsd"] <= 0:
        return {"status": "not_run", "reason": "DeepSeek 未配置或费用上限不足", "usage": safe_usage}

    labels = {
        "fundamental_momentum": "固定财务质量与十二减一月动量",
        "fundamental_momentum_buffer": "固定财务动量与换手缓冲",
        "accrual_quality_momentum": "应计质量与动量",
        "factor_ic_groups_dynamic": "财务因子组动态权重与动量",
        "low_asset_growth_momentum": "低资产增长与动量",
        "fcf_asset_momentum": "自由现金流资产比与动量",
        "ocf_asset_momentum": "经营现金流资产比与动量",
        "momentum_only": "纯动量对照",
    }
    comparisons = result["comparison"]
    candidates = {}
    for strategy, label in labels.items():
        periods = comparisons["strategies"].get(strategy, {})
        candidates[label] = {
            period: {
                "5bp年化百分比": round(periods[period]["5bp"]["cagr"] * 100, 2),
                "5bp最大回撤百分比": round(periods[period]["5bp"]["max_drawdown"] * 100, 2),
                "10bp年化百分比": round(periods[period]["10bp"]["cagr"] * 100, 2),
            }
            for period in ("开发期一", "开发期二") if period in periods
        }
    benchmark_names = {
        "SPY": "标普 500 价格指数",
        "QQQ": "纳斯达克 100 价格指数",
    }
    benchmarks = {
        benchmark_names[symbol]: {
            period: round(comparisons["benchmarks"][symbol][period]["5bp"]["cagr"] * 100, 2)
            for period in ("开发期一", "开发期二")
        }
        for symbol in ("SPY", "QQQ")
    }
    prompt = (
        "请审阅匿名的财务因子与价格动量组合研究摘要，只提出最多三条新的、可证伪假设。"
        "不要输出个股预测、交易信号或参数寻优方案；不要把已看过的区间称为样本外。"
        "每条假设说明经济机制、所需数据、时间顺序验证及预先固定的失败标准；没有新假设时直说。"
        "只用中文回答。\n"
        "数据为 1999 年起的 WIKI 历史日线与 2018 年后的嘉信拆股复权日线，组合按月调仓，"
        "单股权重低于 2%，扣除每边 5/10 基点成本；回报不含股息。"
        "WIKI 已于 2018 年停止更新；用于财务映射的代码只匹配当前 SEC/股票池，缺少完整退市回报，"
        "因此有幸存者偏差，所有结果仅为探索性。财务因子来自按申报日期滞后的 SEC 数据。\n"
        f"同期标普 500 与纳斯达克 100 价格指数的 5 基点年化百分比：{json.dumps(benchmarks, ensure_ascii=False)}\n"
        f"财务/动量候选 5/10 基点年化及回撤百分比：{json.dumps(candidates, ensure_ascii=False)}\n"
        "长期研究目标为扣费后年化严格超过 50% 并跑赢两项基准；请评价哪些经济假设值得预注册，"
        "不能因目标而建议反复调参。"
    )
    response = deepseek_service.complete(
        prompt,
        "你是量化研究审阅助手，只能帮助审阅匿名因子汇总并提出可证伪研究假设，不生成交易决策。",
        max_tokens=700,
        thinking_enabled=False,
    )
    after = deepseek_service.usage()
    review = {
        "status": "completed",
        "model": response["model"],
        "cost_usd": response["costUsd"],
        "scope": "仅含匿名策略区间收益、回撤、基准和数据限制；未发送股票代码、公司名、账户或信号。",
        "text": response["text"],
        "usage_after": {key: after.get(key) for key in ("capUsd", "spentUsd", "reservedUsd", "remainingUsd")},
    }
    REVIEW_FILE.write_text(
        "# DeepSeek 匿名研究审阅\n\n"
        f"模型：{review['model']}\n\n费用：{review['cost_usd']:.6f} 美元\n\n"
        f"范围：{review['scope']}\n\n{review['text']}\n",
        encoding="utf-8",
    )
    return review


def run() -> Path:
    if OUTPUT.exists():
        raise RuntimeError("该固定版本结果已存在，为避免覆盖而停止")
    adjustment_mode = base._schwab_adjustment_mode()
    if adjustment_mode not in {"split_adjusted", "raw"}:
        raise RuntimeError("嘉信拆股复权模式未通过检查，停止拼接")

    model.HISTORY_START = date(1998, 1, 1)
    model.OUTPUT = OUTPUT
    cache_keys = _read_cache_keys()
    eligible = model._eligible_stock_symbols()
    ticker_map = model._read_ticker_map()
    selected_symbols = (eligible & set(ticker_map)) - {"SPY", "QQQ"}
    selected_symbols |= {"SPY", "QQQ"}
    market, load_info = _load_market(selected_symbols, cache_keys, adjustment_mode)
    symbols_with_wiki = set(market) - {"SPY", "QQQ"}
    model._eligible_stock_symbols = lambda: symbols_with_wiki

    full_calendar = [row["date"] for row in market["SPY"]]
    calendar = [day for day in full_calendar if day >= model.HISTORY_START]
    latest_day = calendar[-1]
    model.WINDOWS = {
        "全区间": (date(1999, 1, 1), latest_day),
        "开发期一": (date(1999, 1, 1), date(2008, 12, 31)),
        "开发期二": (date(2009, 1, 1), date(2018, 12, 31)),
        "留出期": (date(2019, 1, 1), latest_day),
    }
    positions = {day: index for index, day in enumerate(calendar)}
    raw_close_arrays = {}
    for symbol, rows in market.items():
        values = np.full(len(calendar), np.nan, dtype=float)
        for row in rows:
            index = positions.get(row["date"])
            if index is not None:
                values[index] = float(row.get("raw_close", row["close"]))
        raw_close_arrays[symbol] = values

    original_features = model._features_at_date

    def features_with_historical_share_price(raw, closes, dollar_volumes, index, price_breaks=None):
        signal_index = index - 1
        filtered = {
            symbol: values for symbol, values in raw.items()
            if symbol in raw_close_arrays
            and np.isfinite(raw_close_arrays[symbol][signal_index])
            and raw_close_arrays[symbol][signal_index] >= model.MIN_SHARE_PRICE
        }
        old_minimum = model.MIN_SHARE_PRICE
        model.MIN_SHARE_PRICE = 0.0
        try:
            return original_features(filtered, closes, dollar_volumes, index, price_breaks)
        finally:
            model.MIN_SHARE_PRICE = old_minimum

    model._features_at_date = features_with_historical_share_price
    original_loader = base.load_market
    base.load_market = lambda: (market, load_info)
    try:
        print(
            f"历史行情已拼接：{len(symbols_with_wiki)} 只股票，"
            f"{calendar[0].isoformat()} 至 {calendar[-1].isoformat()}；开始运行固定版模型。",
            flush=True,
        )
        result_path = model.run()
    finally:
        base.load_market = original_loader
        model._features_at_date = original_features

    result = json.loads(result_path.read_text(encoding="utf-8"))
    audit = load_info["audit"]
    result["data_quality"]["price_source"] = (
        "Nasdaq Data Link WIKI 拆股复权日线（至 2018-03-27）与嘉信官方拆股复权日线；"
        "按每只股票最后一个共同交易日缩放并拼接"
    )
    result["parameters"]["price_return_basis"] = (
        "全区间使用拆股复权价格收益，不含股息再投资；WIKI原始价格按 split_ratio 调整，"
        "与嘉信行情在最后共同交易日对齐"
    )
    result["data_quality"]["point_in_time_universe"] = False
    result["data_quality"]["delisted_return_data"] = False
    result["data_quality"]["reasons"].extend([
        "Nasdaq WIKI/PRICES 最后交易日为 2018-03-27，之后使用嘉信官方行情；WIKI 当前表不提供可验证的历史代码到 SEC CIK 映射。",
        "股票池限于能够匹配当前股票清单与 SEC 代码表的历史证券，退市回报仍缺失，幸存者偏差未消除。",
        "基准为标普 500 与纳斯达克 100 价格指数；回报口径不含股息再投资，另列嘉信 2016 年后 SPY/QQQ ETF 同期结果。",
        "2019 年后的观测区间曾在既有研究中查看，不是未触碰的最终样本外；全结果仅作长期探索性诊断。",
    ])
    result["method"]["price_data_stitching"] = (
        "WIKI按拆股比例调整原始OHLCV；每只证券以WIKI和嘉信最后共同交易日校准价格尺度，"
        "保留WIKI至锚点，随后使用嘉信日线；拆股复权后的历史成交量反向缩放以保持美元成交额"
    )
    result["method"]["deepseek_scope_this_run"] = (
        "仅在本地回测完成后审阅匿名的因子区间汇总，不参与选股、信号或回测计算"
    )
    result["wiki_data_audit"] = audit
    result["actual_schwab_etf_comparison"] = _actual_schwab_etf_comparison(calendar, adjustment_mode)
    result["benchmark_convention"] = (
        "1999 年以来的长期对照采用标普 500 价格指数和 Nasdaq-100 价格指数，不将指数冒称为 ETF；"
        "另列嘉信 2016 年后 SPY/QQQ 实际行情。同一回报口径均不含股息再投资。"
    )
    result["final_test"]["is_fresh"] = False
    result["final_test"]["label"] = "2019 年起的已查看观测区间；不属于全新样本外验证"
    result["target_check"]["fresh_holdout"] = False

    fundamental_metrics = result["comparison"]["strategies"]["fundamental_momentum"]
    zero_trade = fundamental_metrics["开发期一"]["5bp"]
    active_parts = [fundamental_metrics[period]["5bp"] for period in ("开发期二", "留出期")]
    active_multiple = math.prod(part["multiple"] for part in active_parts)
    active_years = sum(part["years"] for part in active_parts)
    result["strategy_activity_audit"] = {
        "zero_trade_period": {
            "start": zero_trade["start"],
            "end": zero_trade["end"],
            "cagr": zero_trade["cagr"],
            "turnover_annualized": zero_trade["turnover_annualized"],
            "interpretation": "该窗口主策略换手为零，组合持有现金；不代表模型已在股票上取得零收益。",
        },
        "active_period_diagnostic": {
            "start": active_parts[0]["start"],
            "end": active_parts[-1]["end"],
            "years": active_years,
            "multiple": active_multiple,
            "cagr": active_multiple ** (1.0 / active_years) - 1.0,
            "interpretation": "剔除前述零换手窗口后的复合年化诊断；留出期已查看，不属于新样本外成绩。",
        },
    }

    try:
        review = _deepseek_review(result)
    except Exception as error:
        review = {"status": "failed", "reason": type(error).__name__}
    result["deepseek_review"] = review
    result = _relabel_proxy_benchmarks(result)
    result_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

    print(json.dumps({
        "result_path": str(result_path),
        "review_path": str(REVIEW_FILE) if REVIEW_FILE.exists() else None,
        "period": [result["data_quality"]["price_start"], result["data_quality"]["price_end"]],
        "historical_symbols": result["data_quality"]["current_stock_universe"],
        "sec_matches": result["data_quality"]["sec_cik_match"],
        "fundamental_symbols": result["data_quality"]["fundamental_tickers_with_history"],
        "wiki_audit": audit,
        "target_check": result["target_check"],
        "deepseek": {key: review.get(key) for key in ("status", "model", "cost_usd", "reason", "usage_after")},
    }, ensure_ascii=False))
    return result_path


if __name__ == "__main__":
    run()
