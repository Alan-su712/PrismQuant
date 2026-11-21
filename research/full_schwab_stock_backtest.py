from __future__ import annotations

import csv
import hashlib
import json
import re
import shutil
import sys
import time
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import quote
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
RESEARCH = ROOT / "research"
sys.path.insert(0, str(RESEARCH))

import robust_stock_backtest as backtest
import schwab_market_data as schwab
import us_largecap_model as model

DATA_DIR = ROOT / "data_clean" / "pre2025" / "schwab_all_stocks"
DAILY_DIR = DATA_DIR / "daily"
STATE_PATH = DATA_DIR / "download_state.json"
UNIVERSE_PATH = DATA_DIR / "current_stock_universe.csv"
RESULT_PATH = RESEARCH / "results" / "robust_stock_backtest_20201101_20261030_schwab_clean_v3.json"
DIRECTORIES = (
    ("纳斯达克挂牌", "https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqlisted.txt"),
    ("其他美国交易所挂牌", "https://www.nasdaqtrader.com/dynamic/SymDir/otherlisted.txt"),
)
NON_COMMON = re.compile(
    r"\b(warrants?|rights?|units?|preferred|preference|depositary shares|"
    r"debentures?|notes?|funds?|etns?|exchange[- ]traded notes?|closed[- ]end)\b",
    re.IGNORECASE,
)
REQUEST_GAP_SECONDS = 0.75


def _read_universe() -> list[dict]:
    by_symbol = {}
    for source, url in DIRECTORIES:
        with urlopen(url, timeout=30) as response:
            lines = response.read().decode("utf-8-sig", errors="replace").splitlines()
        if not lines:
            raise RuntimeError("交易所代码目录为空")
        headers = lines[0].split("|")
        for line in lines[1:]:
            if not line or line.startswith("File Creation Time"):
                continue
            row = dict(zip(headers, line.split("|")))
            symbol = (row.get("Symbol") or row.get("ACT Symbol") or "").strip().upper()
            name = (row.get("Security Name") or "").strip()
            if not symbol or row.get("Test Issue") != "N" or row.get("ETF") != "N":
                continue
            if NON_COMMON.search(name):
                continue
            by_symbol.setdefault(symbol, {
                "symbol": symbol,
                "schwab_symbol": symbol.replace(".", "/"),
                "security_name": name,
                "listing_market": row.get("Exchange") or row.get("Market Category") or "",
                "source": source,
                "cache_key": "T_" + quote(symbol, safe=""),
            })
    return [by_symbol[symbol] for symbol in sorted(by_symbol)]


def _write_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def _write_universe(rows: list[dict]) -> str:
    digest = hashlib.sha256("\n".join(row["symbol"] for row in rows).encode()).hexdigest()
    UNIVERSE_PATH.parent.mkdir(parents=True, exist_ok=True)
    with UNIVERSE_PATH.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    return digest


def _download_one(ticker: str, cache_key: str) -> tuple[int, str | None]:
    path = DAILY_DIR / f"{cache_key.lower()}.csv"
    last_error = None
    for attempt in range(3):
        started = time.monotonic()
        try:
            payload = schwab._request(ticker, "year", 10, "daily", 1)
            candles = payload["candles"]
            count = schwab._write_candles(path, candles, False)
            time.sleep(max(0.0, REQUEST_GAP_SECONDS - (time.monotonic() - started)))
            return count, None
        except schwab.SchwabMarketDataError as error:
            last_error = str(error)
            time.sleep(max(0.0, REQUEST_GAP_SECONDS - (time.monotonic() - started)))
            if "授权无效" in last_error or "访问令牌无效" in last_error:
                raise RuntimeError("嘉信授权失效，已停止请求") from None
            if "触发限流" in last_error:
                time.sleep(60)
                continue
            if attempt < 2 and "HTTP 400" not in last_error:
                time.sleep(2 ** attempt)
                continue
            break
    return 0, last_error or "无历史日线"


def _load_state(universe_hash: str, count: int) -> dict:
    if STATE_PATH.exists():
        state = json.loads(STATE_PATH.read_text(encoding="utf-8"))
        if state.get("universe_hash") != universe_hash:
            raise RuntimeError("交易所代码目录已变化；为避免混用不同名单，请先归档旧下载状态")
        return state
    return {
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "universe_hash": universe_hash,
        "universe_count": count,
        "completed": {},
        "failed": {},
    }


def _audit_price_series(market: dict, symbols: set[str], start, end) -> dict:
    rows = 0
    sub_cent_closes = 0
    below_min_tick_closes = 0
    changes_over_100_pct = 0
    changes_over_1000_pct = 0
    symbols_over_1000_pct = set()
    calendar = [row["date"] for row in market["SPY"]]
    calendar_index = {day: index for index, day in enumerate(calendar)}
    symbols_with_missing_sessions = 0
    long_gap_events = 0
    for symbol in symbols:
        series = market[symbol]
        indices = [calendar_index[row["date"]] for row in series if row["date"] in calendar_index]
        gaps = [right - left - 1 for left, right in zip(indices, indices[1:]) if right - left > 1]
        symbols_with_missing_sessions += bool(gaps)
        long_gap_events += sum(gap >= 21 for gap in gaps)
        previous_close = None
        previous_index = None
        for row in series:
            day = row["date"]
            close = row["close"]
            index = calendar_index.get(day)
            if start <= day <= end:
                rows += 1
                sub_cent_closes += close < 0.01
                below_min_tick_closes += close < 0.0001
                if previous_close and previous_close > 0 and index is not None and previous_index == index - 1:
                    change = close / previous_close - 1.0
                    if change > 1.0:
                        changes_over_100_pct += 1
                    if change > 10.0:
                        changes_over_1000_pct += 1
                        symbols_over_1000_pct.add(symbol)
            previous_close = close
            previous_index = index
    return {
        "status": "历史挂牌名单和退市价格缺失；本次收益仅用于诊断，不可作为模型有效表现",
        "metrics_suitable_for_decision": False,
        "daily_rows_reviewed": rows,
        "close_below_0_01_count": sub_cent_closes,
        "close_below_0_0001_count": below_min_tick_closes,
        "daily_changes_over_100_pct_count": changes_over_100_pct,
        "daily_changes_over_1000_pct_count": changes_over_1000_pct,
        "symbols_with_changes_over_1000_pct_count": len(symbols_over_1000_pct),
        "quarantined_price_jumps": changes_over_1000_pct,
        "quarantined_symbol_count": len(symbols_over_1000_pct),
        "symbols_with_missing_sessions": symbols_with_missing_sessions,
        "gaps_of_at_least_21_sessions": long_gap_events,
        "price_jump_rule": "只统计 SPY 交易日历上相邻两日都有报价的变化；超过 11 倍的单日上跳从收益序列中隔离，且该日期不进入训练窗口。",
        "reconciliation_needed": "历史当前挂牌名单存在幸存者偏差；长时间缺报价的样本已切断，仍需有历史时点名单及退市回报才能形成正式结论。",
    }


def run_cached() -> Path:
    if RESULT_PATH.exists():
        raise RuntimeError("此版本的最终留出回测结果已存在，未重复评估")
    if not UNIVERSE_PATH.exists() or not STATE_PATH.exists():
        raise RuntimeError("本地没有完整的嘉信全市场日线缓存和代码映射")
    universe = list(csv.DictReader(UNIVERSE_PATH.open("r", newline="", encoding="utf-8-sig")))
    state = json.loads(STATE_PATH.read_text(encoding="utf-8"))
    if not state.get("finished"):
        raise RuntimeError("嘉信全市场行情下载尚未完成")
    captured_at = state.get("updated_at") or state.get("created_at") or ""

    empty_lean = DATA_DIR / "lean_empty"
    (empty_lean / "daily").mkdir(parents=True, exist_ok=True)
    factors = ROOT / "Lean" / "Data" / "equity" / "usa" / "factor_files"
    if factors.exists():
        shutil.copytree(factors, empty_lean / "factor_files", dirs_exist_ok=True)
    model.DATA_ROOT = empty_lean
    model.SCHWAB_DAILY = DAILY_DIR
    aliases = {row["cache_key"].upper(): row["symbol"] for row in universe}
    model.PIT_FILE = DATA_DIR / "no_point_in_time_universe.csv"
    market, source_counts = model.load_market()
    backtest.OUTPUT = RESULT_PATH
    result_path = backtest.run()
    result = json.loads(result_path.read_text(encoding="utf-8"))
    scope = result["scope"]
    scope["all_us_stocks_included"] = False
    scope["options_included"] = False
    scope["options_note"] = "本版本仅含个股日线，不含期权。"
    scope["stock_universe"] = {
        "source": "Nasdaq Trader 当前挂牌目录，经嘉信逐代码拉取日线",
        "directory_as_of": captured_at,
        "current_common_equity_candidates": len(universe),
        "schwab_history_success_count": sum(
            bool(value) for key, value in state["completed"].items() if key not in {"spy", "qqq"}
        ),
        "schwab_empty_history_response_count": sum(
            value == 0 for key, value in state["completed"].items() if key not in {"spy", "qqq"}
        ),
        "schwab_history_failure_count": len(state["failed"]),
        "survivorship_note": "使用当前挂牌名单回溯，未补入已退市股票；不代表 2020 年历史全市场。",
        "security_filter": "排除 ETF、测试证券、权证、认购权、单位、优先股、债券和基金；保留普通股、类别股、存托股及房地产信托。",
    }
    scope["data_quality_review"] = _audit_price_series(
        market, set(scope["model_stocks"]), backtest.START,
        date.fromisoformat(result["effective_period"]["end"]),
    )
    scope["return_basis"] = "嘉信日线抽样重叠数据指向拆股复权，但未逐代码验证；超过 11 倍单日上跳已隔离；不含股息总回报。"
    scope["daily_source_counts"] = source_counts
    result["model_version"] = model.MODEL_VERSION
    result["notes"].append("特征和 21 交易日标签必须与 SPY 交易日历逐日对齐，缺报价的区间不跨段拼接。")
    result["notes"].append("超过 11 倍的单日上跳缺少逐代码公司行动佐证，已从训练窗口与持仓收益中隔离；相关股票重新积累连续样本后才重新纳入。")
    result["notes"].append("当前挂牌名单回溯存在幸存者偏差，且没有完整退市回报；所有结论仍为探索性研究。")
    result_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result_path


def run() -> Path:
    if RESULT_PATH.exists():
        raise RuntimeError("此版本的最终留出回测结果已存在，未重复评估")
    if not schwab.ready():
        raise RuntimeError("未检测到已授权的嘉信行情连接")

    universe = _read_universe()
    universe_hash = _write_universe(universe)
    captured_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    state = _load_state(universe_hash, len(universe) + 2)
    state["updated_at"] = captured_at
    state["current_listings_count"] = len(universe)
    state["completed"].pop("SPY", None)
    state["completed"].pop("QQQ", None)
    _write_json(STATE_PATH, state)

    requests = [(row["schwab_symbol"], row["cache_key"]) for row in universe]
    requests.extend((("SPY", "spy"), ("QQQ", "qqq")))
    initial_completed = sum(cache_key in state["completed"] for _, cache_key in requests)
    attempted = 0
    started_all = time.monotonic()
    print(f"嘉信股票日线下载开始：{len(universe)} 个当前挂牌个股，另含 SPY/QQQ 基准。", flush=True)

    for ticker, cache_key in requests:
        if cache_key in state["completed"]:
            continue
        state["failed"].pop(cache_key, None)
        count, error = _download_one(ticker, cache_key)
        attempted += 1
        if error:
            state["failed"][cache_key] = error
            if "限流" in error:
                state["updated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
                _write_json(STATE_PATH, state)
                raise RuntimeError("嘉信持续限流，已保存断点；稍后可从未完成代码继续")
        else:
            state["completed"][cache_key] = count
            state["failed"].pop(cache_key, None)
        if attempted % 25 == 0 or initial_completed + attempted == len(requests):
            state["updated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
            _write_json(STATE_PATH, state)
            done = initial_completed + attempted
            elapsed = max(1.0, time.monotonic() - started_all)
            rate = attempted / elapsed
            remaining = max(0, len(requests) - done)
            eta_minutes = remaining / max(rate, 0.01) / 60
            print(
                f"已完成 {done}/{len(requests)}；有历史日线 {sum(bool(v) for v in state['completed'].values())}；"
                f"失败 {len(state['failed'])}；预计剩余 {eta_minutes:.0f} 分钟。",
                flush=True,
            )

    state["updated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    state["finished"] = True
    _write_json(STATE_PATH, state)
    print("日线下载完成，开始运行扩展窗口与留出区间回测。", flush=True)

    return run_cached()


if __name__ == "__main__":
    try:
        output = run_cached() if "--cached" in sys.argv[1:] else run()
        print(f"全市场个股回测结果：{output}", flush=True)
    except Exception as error:
        print(f"运行停止：{type(error).__name__}: {error}", flush=True)
        raise
