"""PrismQuant Research OS 2.0 — DuckDB 本地富微观数据仓（彻底告别裸 K 与小样本玩具）。

核心职责：
1. 自动分页深拉 3,000 ~ 10,000+ 根历史数据，增量持久化到本机 DuckDB；
2. 完整保留真实订单流 12 字段（quote_vol / trade_count / taker_buy_base_vol / taker_buy_quote_vol），
   并对齐历史持仓量（OI）、历史资金费率（Funding Rate）与主动买卖多空比（Taker L/S Ratio）；
3. 严格执行裸 K 门禁评级（L3 完整微结构+OI+费率 / L2 真实订单流 / L1 裸 K 警告）与样本量深度告警；
4. 提供多标的对齐面板导出（供截面 + 动量双引擎与纯数学 CTA 使用）与硬锁 80%/20% OOS 切分。
"""

from __future__ import annotations

import concurrent.futures
import contextlib
import hashlib
import json
import math
import threading
import time
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping, Sequence

import duckdb
import numpy as np

from quant_system.io_utils import FileLock
from quant_system.paths import RUNTIME

DEFAULT_WAREHOUSE_PATH = RUNTIME / "research_os" / "market_warehouse.duckdb"
_DUCKDB_LOCK = threading.RLock()
_SCHEMA_VERSION = 2
_SCHEMA_INIT_LOCK = threading.Lock()
_INITIALIZED_SCHEMAS: set[tuple[str, int]] = set()


def _invalidate_research_caches(db_path: Path) -> None:
    """数据仓写操作提交后立即失效对应仓库的 L1/L2 研究计算缓存。"""
    try:
        from quant_system.research_os.service import clear_research_result_caches

        clear_research_result_caches(Path(db_path))
    except Exception:  # noqa: BLE001
        pass


def _migrate_sec_structured_events_pk_if_needed(con: duckdb.DuckDBPyConnection) -> None:
    """兼容已有旧版 DuckDB 库：若 sec_structured_events 主键未包含 event_type，安全迁移扩展主键。"""
    try:
        rows = con.execute(
            "SELECT constraint_text FROM duckdb_constraints() "
            "WHERE table_name = 'sec_structured_events' AND constraint_type = 'PRIMARY KEY'"
        ).fetchall()
    except Exception:  # noqa: BLE001
        return
    if not rows:
        return
    pk_text = " ".join(str(r[0] or "") for r in rows).lower()
    if "event_type" in pk_text:
        return
    con.execute("BEGIN TRANSACTION")
    try:
        con.execute("DROP TABLE IF EXISTS sec_structured_events__v2")
        con.execute(
            """
            CREATE TABLE sec_structured_events__v2 (
                symbol TEXT NOT NULL,
                form_type TEXT NOT NULL,
                filed_date TEXT NOT NULL,
                available_date TEXT NOT NULL,
                accession_no TEXT NOT NULL,
                event_type TEXT NOT NULL,
                polarity DOUBLE NOT NULL,
                confidence DOUBLE NOT NULL,
                net_insider_usd DOUBLE,
                insider_role TEXT,
                extractor TEXT,
                summary TEXT,
                updated_utc TEXT NOT NULL,
                PRIMARY KEY (symbol, form_type, accession_no, event_type)
            )
            """
        )
        con.execute(
            """
            INSERT OR REPLACE INTO sec_structured_events__v2 (
                symbol, form_type, filed_date, available_date, accession_no,
                event_type, polarity, confidence, net_insider_usd, insider_role,
                extractor, summary, updated_utc
            )
            SELECT
                symbol, form_type, filed_date, available_date, accession_no,
                event_type, polarity, confidence, net_insider_usd, insider_role,
                extractor, summary, updated_utc
            FROM sec_structured_events
            """
        )
        con.execute("DROP TABLE sec_structured_events")
        con.execute("ALTER TABLE sec_structured_events__v2 RENAME TO sec_structured_events")
        con.execute("COMMIT")
    except Exception:
        try:
            con.execute("ROLLBACK")
        except Exception:
            pass
        raise


def _ensure_warehouse_schema(
    con: duckdb.DuckDBPyConnection,
    db_path: Path,
    *,
    existed_nonempty: bool,
) -> None:
    """按 (resolved_path, schema_version) 缓存已初始化集合，避免每次只读连接重跑 9 张表 DDL 拖慢持锁。"""
    resolved_key = (str(Path(db_path).resolve()), _SCHEMA_VERSION)
    if existed_nonempty:
        with _SCHEMA_INIT_LOCK:
            if resolved_key in _INITIALIZED_SCHEMAS:
                return
    con.execute(_CREATE_SCHEMA_SQL)
    _migrate_sec_structured_events_pk_if_needed(con)
    with _SCHEMA_INIT_LOCK:
        _INITIALIZED_SCHEMAS.add(resolved_key)


@contextlib.contextmanager
def warehouse_connection(db_path: Path = DEFAULT_WAREHOUSE_PATH) -> Iterator[duckdb.DuckDBPyConnection]:
    """跨进程文件锁 + 进程内可重入锁保护的 DuckDB 短连接上下文，彻底消除 Windows 文件锁 IOException。"""
    eff_path = Path(db_path)
    eff_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = eff_path.with_suffix(eff_path.suffix + ".lock")
    with _DUCKDB_LOCK:
        with FileLock(lock_path, timeout_s=20.0):
            existed_nonempty = False
            try:
                existed_nonempty = eff_path.is_file() and eff_path.stat().st_size > 0
            except OSError:
                existed_nonempty = False
            last_err: Exception | None = None
            con: duckdb.DuckDBPyConnection | None = None
            for attempt in range(8):
                try:
                    con = duckdb.connect(str(eff_path))
                    break
                except Exception as err:  # noqa: BLE001
                    last_err = err
                    time.sleep(0.12 * (attempt + 1))
            if con is None:
                raise last_err or RuntimeError(f"无法打开 DuckDB 文件: {eff_path}")
            try:
                _ensure_warehouse_schema(con, eff_path, existed_nonempty=existed_nonempty)
                yield con
            finally:
                try:
                    con.close()
                except Exception:
                    pass

CRYPTO_RICH_UNIVERSE: tuple[str, ...] = (
    "BTCUSDT",
    "ETHUSDT",
    "SOLUSDT",
    "BNBUSDT",
    "XRPUSDT",
    "DOGEUSDT",
    "ADAUSDT",
    "AVAXUSDT",
    "LINKUSDT",
    "SUIUSDT",
    "LTCUSDT",
    "ARBUSDT",
)

CRYPTO_BROAD_36_UNIVERSE: tuple[str, ...] = (
    *CRYPTO_RICH_UNIVERSE,
    "NEARUSDT", "APTUSDT", "INJUSDT", "OPUSDT", "FILUSDT", "ATOMUSDT",
    "TRXUSDT", "TONUSDT", "BCHUSDT", "DOTUSDT", "UNIUSDT", "ETCUSDT",
    "AAVEUSDT", "RENDERUSDT", "FETUSDT", "TIAUSDT", "SEIUSDT", "WLDUSDT",
    "JUPUSDT", "PENDLEUSDT", "ENAUSDT", "HBARUSDT", "XLMUSDT", "1000PEPEUSDT",
)

TRADFI_RICH_UNIVERSE: tuple[str, ...] = (
    "SPY",
    "QQQ",
    "NVDA",
    "AAPL",
    "MSFT",
    "AMZN",
    "META",
    "TSLA",
    "AMD",
    "AVGO",
    "GLD",
    "TLT",
)

def _build_tradfi_broad_50_universe() -> tuple[str, ...]:
    try:
        from quant_system.strategy.registry import BROAD_QUANT_50_UNIVERSE

        base = list(TRADFI_RICH_UNIVERSE) + list(BROAD_QUANT_50_UNIVERSE)
    except Exception:
        base = list(TRADFI_RICH_UNIVERSE)
    seen: set[str] = set()
    out: list[str] = []
    for s in base:
        u = str(s).strip().upper()
        if u and u not in seen:
            seen.add(u)
            out.append(u)
    return tuple(out)


TRADFI_BROAD_50_UNIVERSE: tuple[str, ...] = _build_tradfi_broad_50_universe()

_INTERVAL_SEC: dict[str, int] = {
    "1m": 60,
    "5m": 300,
    "15m": 900,
    "1h": 3600,
    "4h": 14400,
    "1d": 86400,
}

_CREATE_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS rich_bars (
    market VARCHAR NOT NULL,
    symbol VARCHAR NOT NULL,
    interval VARCHAR NOT NULL,
    ts BIGINT NOT NULL,
    o DOUBLE NOT NULL,
    h DOUBLE NOT NULL,
    l DOUBLE NOT NULL,
    c DOUBLE NOT NULL,
    v DOUBLE NOT NULL,
    qv DOUBLE DEFAULT 0.0,
    trades BIGINT DEFAULT 0,
    tbv DOUBLE DEFAULT 0.0,
    tbqv DOUBLE DEFAULT 0.0,
    oi DOUBLE DEFAULT 0.0,
    oi_usd DOUBLE DEFAULT 0.0,
    funding_rate DOUBLE DEFAULT 0.0,
    taker_ls_ratio DOUBLE DEFAULT 1.0,
    source VARCHAR DEFAULT '',
    PRIMARY KEY (market, symbol, interval, ts)
);
CREATE TABLE IF NOT EXISTS warehouse_sync_log (
    market VARCHAR NOT NULL,
    symbol VARCHAR NOT NULL,
    interval VARCHAR NOT NULL,
    bar_count BIGINT NOT NULL,
    min_ts BIGINT NOT NULL,
    max_ts BIGINT NOT NULL,
    richness_level VARCHAR NOT NULL,
    source VARCHAR NOT NULL,
    synced_utc VARCHAR NOT NULL,
    PRIMARY KEY (market, symbol, interval)
);
CREATE TABLE IF NOT EXISTS corporate_actions (
    market VARCHAR NOT NULL,
    symbol VARCHAR NOT NULL,
    effective_ts BIGINT NOT NULL,
    action_type VARCHAR NOT NULL,
    split_ratio DOUBLE DEFAULT 1.0,
    prev_close DOUBLE DEFAULT 0.0,
    open_price DOUBLE DEFAULT 0.0,
    volume_ratio DOUBLE DEFAULT 1.0,
    auto_detected BOOLEAN DEFAULT TRUE,
    note VARCHAR DEFAULT '',
    detected_utc VARCHAR DEFAULT '',
    PRIMARY KEY (market, symbol, effective_ts)
);
CREATE TABLE IF NOT EXISTS options_surface_snapshots (
    as_of_date VARCHAR NOT NULL,
    symbol VARCHAR NOT NULL,
    captured_utc VARCHAR NOT NULL,
    spot DOUBLE DEFAULT 0.0,
    iv_30d DOUBLE,
    iv_90d DOUBLE,
    term_ratio_30_90 DOUBLE,
    skew_25d DOUBLE,
    put_call_vol_ratio DOUBLE,
    put_call_oi_ratio DOUBLE,
    total_net_gex_m DOUBLE DEFAULT 0.0,
    zero_gamma_flip DOUBLE,
    gamma_regime VARCHAR DEFAULT 'TRANSITION_ZONE',
    left_tail_prob DOUBLE DEFAULT 0.0,
    n_contracts BIGINT DEFAULT 0,
    data_source VARCHAR DEFAULT 'schwab_opra_live',
    PRIMARY KEY (as_of_date, symbol)
);
CREATE TABLE IF NOT EXISTS macro_pit_series (
    series_id TEXT NOT NULL,
    obs_date TEXT NOT NULL,
    available_date TEXT NOT NULL,
    value DOUBLE NOT NULL,
    source TEXT DEFAULT '',
    updated_utc TEXT DEFAULT '',
    PRIMARY KEY (series_id, obs_date)
);
CREATE TABLE IF NOT EXISTS sec_pit_filings (
    symbol TEXT NOT NULL,
    form_type TEXT NOT NULL,
    filed_date TEXT NOT NULL,
    accession_no TEXT NOT NULL,
    items TEXT DEFAULT '',
    net_insider_usd DOUBLE,
    sentiment_tag TEXT DEFAULT '',
    source TEXT DEFAULT '',
    updated_utc TEXT DEFAULT '',
    PRIMARY KEY (symbol, form_type, accession_no)
);
CREATE TABLE IF NOT EXISTS tradfi_shadow_perp_snapshots (
    captured_utc TEXT NOT NULL,
    as_of_date TEXT NOT NULL,
    us_symbol TEXT NOT NULL,
    perp_symbol TEXT NOT NULL,
    venue TEXT NOT NULL,
    session_phase TEXT DEFAULT '',
    mark_price DOUBLE DEFAULT 0.0,
    basis_bps DOUBLE DEFAULT 0.0,
    funding_rate_pct DOUBLE DEFAULT 0.0,
    oi_usd DOUBLE DEFAULT 0.0,
    l2_ofi_top20 DOUBLE DEFAULT 0.0,
    bid_depth_usd DOUBLE DEFAULT 0.0,
    ask_depth_usd DOUBLE DEFAULT 0.0,
    spread_bps DOUBLE DEFAULT 0.0,
    PRIMARY KEY (captured_utc, perp_symbol, venue)
);
CREATE TABLE IF NOT EXISTS sec_structured_events (
    symbol TEXT NOT NULL,
    form_type TEXT NOT NULL,
    filed_date TEXT NOT NULL,
    available_date TEXT NOT NULL,
    accession_no TEXT NOT NULL,
    event_type TEXT NOT NULL,
    polarity DOUBLE NOT NULL,
    confidence DOUBLE NOT NULL,
    net_insider_usd DOUBLE,
    insider_role TEXT,
    extractor TEXT,
    summary TEXT,
    updated_utc TEXT NOT NULL,
    PRIMARY KEY (symbol, form_type, accession_no, event_type)
);
"""


def _connect(db_path: Path = DEFAULT_WAREHOUSE_PATH) -> duckdb.DuckDBPyConnection:
    eff_path = Path(db_path)
    eff_path.parent.mkdir(parents=True, exist_ok=True)
    existed_nonempty = False
    try:
        existed_nonempty = eff_path.is_file() and eff_path.stat().st_size > 0
    except OSError:
        existed_nonempty = False
    last_err: Exception | None = None
    con: duckdb.DuckDBPyConnection | None = None
    for attempt in range(8):
        try:
            con = duckdb.connect(str(eff_path))
            break
        except Exception as err:  # noqa: BLE001
            last_err = err
            time.sleep(0.10 * (attempt + 1))
    if con is None:
        raise last_err or RuntimeError(f"无法打开 DuckDB 文件: {eff_path}")
    _ensure_warehouse_schema(con, eff_path, existed_nonempty=existed_nonempty)
    return con


def _http_get_json(url: str, timeout: float = 8.0) -> Any:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "PrismQuant-ResearchOS/2.0",
            "Accept": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read(8 * 1024 * 1024)
    return json.loads(raw.decode("utf-8", errors="replace"))


def _probe_binance_fapi_reachable(http_get_json: Callable[[str, float], Any] | None = None) -> bool:
    """快速探活 fapi.binance.com（2.5s 超时），不可达时避免 12 标的串行白等数百秒。"""
    if http_get_json is not None:
        return True
    try:
        _http_get_json("https://fapi.binance.com/fapi/v1/ping", timeout=2.5)
        return True
    except Exception:
        return False


def _fetch_binance_rich_klines_paginated(
    symbol: str,
    interval: str = "15m",
    target_bars: int = 3000,
    *,
    http_get_json: Callable[[str, float], Any] | None = None,
    prefer_fapi: bool = False,
) -> tuple[list[dict[str, Any]], str]:
    """自动向前分页拉取币安 12 字段完整订单流 K 线（稳定优先 data-api.binance.vision，可达时可直连 fapi 永续）。"""
    getter = http_get_json or _http_get_json
    sym = symbol.upper()
    lim_total = max(500, min(10000, int(target_bars)))
    step_ms = _INTERVAL_SEC.get(interval, 900) * 1000

    endpoints = (
        [
            ("binance_fapi_rich", "https://fapi.binance.com/fapi/v1/klines"),
            ("binance_vision_rich", "https://data-api.binance.vision/api/v3/klines"),
        ]
        if prefer_fapi
        else [
            ("binance_vision_rich", "https://data-api.binance.vision/api/v3/klines"),
            ("binance_fapi_rich", "https://fapi.binance.com/fapi/v1/klines"),
        ]
    )

    for src_name, base_url in endpoints:
        collected: dict[int, dict[str, Any]] = {}
        end_ms: int | None = None
        pages = int(math.ceil(lim_total / 1000.0)) + 1
        failed = False
        for _ in range(min(pages, 12)):
            params: dict[str, Any] = {"symbol": sym, "interval": interval, "limit": 1000}
            if end_ms is not None:
                params["endTime"] = end_ms
            url = f"{base_url}?{urllib.parse.urlencode(params)}"
            try:
                rows = getter(url, 5.0)
            except Exception:
                failed = True
                break
            if not isinstance(rows, list) or not rows:
                break
            earliest_ms: int | None = None
            for row in rows:
                if not isinstance(row, list) or len(row) < 11:
                    continue
                try:
                    open_ms = int(float(row[0]))
                    ts = open_ms // 1000
                    o, h, l, c, v = float(row[1]), float(row[2]), float(row[3]), float(row[4]), float(row[5])
                    qv = float(row[7])
                    trades = int(float(row[8]))
                    tbv = float(row[9])
                    tbqv = float(row[10])
                except (TypeError, ValueError):
                    continue
                if c <= 0 or ts <= 0:
                    continue
                if earliest_ms is None or open_ms < earliest_ms:
                    earliest_ms = open_ms
                collected[ts] = {
                    "t": ts,
                    "o": o,
                    "h": max(h, o, c),
                    "l": min(l, o, c),
                    "c": c,
                    "v": max(0.0, v),
                    "qv": max(0.0, qv),
                    "n": max(0, trades),
                    "tbv": max(0.0, min(v, tbv)),
                    "tbqv": max(0.0, min(qv, tbqv)) if qv > 0 else max(0.0, tbqv),
                    "oi": 0.0,
                    "oi_usd": 0.0,
                    "funding_rate": 0.0,
                    "taker_ls_ratio": 1.0,
                    "source": src_name,
                }
            if len(collected) >= lim_total or earliest_ms is None or len(rows) < 500:
                break
            end_ms = earliest_ms - step_ms
            time.sleep(0.04)

        if collected and not (failed and len(collected) < 300):
            ordered = [collected[k] for k in sorted(collected.keys())][-lim_total:]
            return ordered, src_name

    return [], "unavailable"


_BYBIT_KLINE_INTERVAL_MAP: dict[str, str] = {
    "1m": "1",
    "5m": "5",
    "15m": "15",
    "30m": "30",
    "1h": "60",
    "2h": "120",
    "4h": "240",
    "1d": "D",
}

_OKX_KLINE_BAR_MAP: dict[str, str] = {
    "1m": "1m",
    "5m": "5m",
    "15m": "15m",
    "30m": "30m",
    "1h": "1H",
    "2h": "2H",
    "4h": "4H",
    "1d": "1D",
}

_BYBIT_OI_INTERVAL_MAP: dict[str, str] = {
    "5m": "5min",
    "15m": "15min",
    "30m": "30min",
    "1h": "1h",
    "2h": "1h",
    "4h": "4h",
    "1d": "1d",
}

_OKX_OI_PERIOD_MAP: dict[str, str] = {
    "5m": "5m",
    "15m": "15m",
    "30m": "30m",
    "1h": "1H",
    "2h": "2H",
    "4h": "4H",
    "1d": "1D",
}

_CRYPTO_PLATFORM_VENUES: tuple[str, ...] = (
    "binance",
    "bybit",
    "okx",
    "bitget",
    "gateio",
    "kucoin",
    "hyperliquid",
)

_TRADFI_PLATFORM_VENUES: tuple[str, ...] = ("schwab", "ibkr", "alpaca", "tradier")


def _resolve_active_crypto_venue(preferred_venue: str | None = None) -> str:
    """解析用户当前激活的加密交易平台（支持 Binance/Bybit/OKX/Bitget/Gate.io/KuCoin/Hyperliquid）。"""
    if preferred_venue:
        v = str(preferred_venue).strip().lower()
        if v in _CRYPTO_PLATFORM_VENUES:
            return v
    try:
        from quant_system.runtime_config import load_runtime_config

        rt = load_runtime_config()
        v = str(rt.venue or "").strip().lower()
        if v in _CRYPTO_PLATFORM_VENUES:
            return v
    except Exception:
        pass
    return "binance"


def _resolve_active_tradfi_venue(preferred_venue: str | None = None) -> str:
    """解析用户当前激活的美股券商平台（支持 Schwab/IBKR/Alpaca/Tradier）。"""
    if preferred_venue:
        v = str(preferred_venue).strip().lower()
        if v in _TRADFI_PLATFORM_VENUES:
            return v
    try:
        from quant_system.runtime_config import load_runtime_config

        rt = load_runtime_config()
        v = str(rt.venue or "").strip().lower()
        if v in _TRADFI_PLATFORM_VENUES:
            return v
    except Exception:
        pass
    return "schwab"


def _apply_bvc_to_ohlcv_bars(bars: list[dict[str, Any]], *, source: str) -> list[dict[str, Any]]:
    """对缺乏原生 takerBuyVol 的交易所官方永续 K 线应用 Bulk Volume Classification 估算主动买卖流。"""
    if not bars:
        return []
    classified = _bvc_classify_subbars(bars)
    out: list[dict[str, Any]] = []
    for b in classified:
        c = float(b["c"])
        v = max(0.0, float(b["v"]))
        qv = max(0.0, float(b.get("qv") or (v * c)))
        tbv = max(0.0, min(v, float(b.get("tbv") or (v * 0.5))))
        ratio = (tbv / v) if v > 0.0 else 0.5
        tbqv = qv * ratio
        est_trades = int(b.get("n") or 0)
        if est_trades <= 0:
            est_trades = max(1, int(round(qv / 2500.0))) if qv > 0.0 else 1
        out.append({
            "t": int(b["t"]),
            "o": float(b["o"]),
            "h": float(b["h"]),
            "l": float(b["l"]),
            "c": c,
            "v": v,
            "qv": qv,
            "n": est_trades,
            "tbv": tbv,
            "tbqv": tbqv,
            "oi": 0.0,
            "oi_usd": 0.0,
            "funding_rate": 0.0,
            "taker_ls_ratio": 1.0,
            "source": source,
        })
    return out


def _fetch_bybit_rich_klines_paginated(
    symbol: str,
    interval: str = "15m",
    target_bars: int = 3000,
    *,
    http_get_json: Callable[[str, float], Any] | None = None,
) -> tuple[list[dict[str, Any]], str]:
    """直连 Bybit V5 官方永续分页 K 线（category=linear），结合 BVC 构造富微结构柱。"""
    getter = http_get_json or _http_get_json
    sym = symbol.upper()
    by_iv = _BYBIT_KLINE_INTERVAL_MAP.get(interval, "15")
    lim_total = max(500, min(10000, int(target_bars)))
    step_ms = _INTERVAL_SEC.get(interval, 900) * 1000
    collected: dict[int, dict[str, Any]] = {}
    end_ms: int | None = None
    pages = int(math.ceil(lim_total / 1000.0)) + 1

    for _ in range(min(pages, 12)):
        params: dict[str, Any] = {
            "category": "linear",
            "symbol": sym,
            "interval": by_iv,
            "limit": 1000,
        }
        if end_ms is not None:
            params["end"] = end_ms
        url = f"https://api.bybit.com/v5/market/kline?{urllib.parse.urlencode(params)}"
        try:
            payload = getter(url, 6.0)
        except Exception:
            break
        if not isinstance(payload, dict) or int(payload.get("retCode", -1)) != 0:
            break
        rows = ((payload.get("result") or {}).get("list")) or []
        if not isinstance(rows, list) or not rows:
            break
        earliest_ms: int | None = None
        for row in rows:
            if not isinstance(row, list) or len(row) < 6:
                continue
            try:
                open_ms = int(float(row[0]))
                ts = open_ms // 1000
                o, h, l, c, v = float(row[1]), float(row[2]), float(row[3]), float(row[4]), float(row[5])
                qv = float(row[6]) if len(row) >= 7 else (v * c)
            except (TypeError, ValueError):
                continue
            if c <= 0 or ts <= 0:
                continue
            if earliest_ms is None or open_ms < earliest_ms:
                earliest_ms = open_ms
            collected[ts] = {
                "t": ts,
                "o": o,
                "h": max(h, o, c),
                "l": min(l, o, c),
                "c": c,
                "v": max(0.0, v),
                "qv": max(0.0, qv),
            }
        if len(collected) >= lim_total or earliest_ms is None or len(rows) < 200:
            break
        end_ms = earliest_ms - step_ms
        time.sleep(0.04)

    if not collected:
        return [], "unavailable"
    ordered = [collected[k] for k in sorted(collected.keys())][-lim_total:]
    return _apply_bvc_to_ohlcv_bars(ordered, source="bybit_v5_rich"), "bybit_v5_rich"


def _fetch_okx_rich_klines_paginated(
    symbol: str,
    interval: str = "15m",
    target_bars: int = 3000,
    *,
    http_get_json: Callable[[str, float], Any] | None = None,
) -> tuple[list[dict[str, Any]], str]:
    """直连 OKX V5 官方永续分页 K 线（BTC-USDT-SWAP），结合 BVC 构造富微结构柱。"""
    getter = http_get_json or _http_get_json
    inst_id = _to_okx_swap_inst_id(symbol)
    bar_str = _OKX_KLINE_BAR_MAP.get(interval, "15m")
    lim_total = max(500, min(10000, int(target_bars)))
    collected: dict[int, dict[str, Any]] = {}
    after_ms: int | None = None
    pages = int(math.ceil(lim_total / 300.0)) + 1

    for page_idx in range(min(pages, 16)):
        endpoint = (
            "https://www.okx.com/api/v5/market/candles"
            if page_idx == 0
            else "https://www.okx.com/api/v5/market/history-candles"
        )
        params: dict[str, Any] = {"instId": inst_id, "bar": bar_str, "limit": 300}
        if after_ms is not None:
            params["after"] = str(after_ms)
        url = f"{endpoint}?{urllib.parse.urlencode(params)}"
        try:
            payload = getter(url, 6.0)
        except Exception:
            break
        if not isinstance(payload, dict) or str(payload.get("code", "")) != "0":
            break
        rows = payload.get("data") or []
        if not isinstance(rows, list) or not rows:
            break
        earliest_ms: int | None = None
        for row in rows:
            if not isinstance(row, list) or len(row) < 6:
                continue
            try:
                open_ms = int(float(row[0]))
                ts = open_ms // 1000
                o, h, l, c = float(row[1]), float(row[2]), float(row[3]), float(row[4])
                v = float(row[6]) if len(row) >= 7 and float(row[6]) > 0 else float(row[5])
                qv = float(row[7]) if len(row) >= 8 and float(row[7]) > 0 else (v * c)
            except (TypeError, ValueError):
                continue
            if c <= 0 or ts <= 0:
                continue
            if earliest_ms is None or open_ms < earliest_ms:
                earliest_ms = open_ms
            collected[ts] = {
                "t": ts,
                "o": o,
                "h": max(h, o, c),
                "l": min(l, o, c),
                "c": c,
                "v": max(0.0, v),
                "qv": max(0.0, qv),
            }
        if len(collected) >= lim_total or earliest_ms is None or len(rows) < 50:
            break
        after_ms = earliest_ms
        time.sleep(0.04)

    if not collected:
        return [], "unavailable"
    ordered = [collected[k] for k in sorted(collected.keys())][-lim_total:]
    return _apply_bvc_to_ohlcv_bars(ordered, source="okx_v5_rich"), "okx_v5_rich"


def _fetch_crypto_omni_adapter_klines(
    venue: str,
    symbol: str,
    interval: str = "15m",
    target_bars: int = 1000,
) -> tuple[list[dict[str, Any]], str]:
    """为 Bitget / Gate.io / KuCoin / Hyperliquid 等已接入永续所直连本平台官方适配器拉取 K 线。"""
    try:
        from quant_system.venues.perps.registry import get_omni_adapter

        ex = get_omni_adapter(venue)
        raw = ex.klines(symbol.upper(), interval=interval, limit=min(1000, max(200, int(target_bars))), closed_only=True)
        dicts = _bars_to_warehouse_dicts(raw)
        if not dicts:
            return [], "unavailable"
        src = f"{venue}_perp_rich"
        return _apply_bvc_to_ohlcv_bars(dicts, source=src), src
    except Exception:
        return [], "unavailable"


def _fetch_crypto_platform_rich_klines(
    symbol: str,
    interval: str = "15m",
    target_bars: int = 3000,
    *,
    preferred_venue: str | None = None,
    http_get_json: Callable[[str, float], Any] | None = None,
    prefer_fapi: bool = True,
) -> tuple[list[dict[str, Any]], str]:
    """加密研究台平台优先路由：按用户当前激活交易所优先拉取官方永续 K 线，受限时按官方容灾链切换。"""
    venue = _resolve_active_crypto_venue(preferred_venue)
    if venue == "bybit":
        order = ["bybit", "binance", "okx"]
    elif venue == "okx":
        order = ["okx", "bybit", "binance"]
    elif venue in {"bitget", "gateio", "kucoin", "hyperliquid"}:
        order = [venue, "binance", "bybit", "okx"]
    else:
        order = ["binance", "bybit", "okx"]

    for v in order:
        if v == "binance":
            bars, src = _fetch_binance_rich_klines_paginated(
                symbol,
                interval=interval,
                target_bars=target_bars,
                http_get_json=http_get_json,
                prefer_fapi=prefer_fapi,
            )
        elif v == "bybit":
            bars, src = _fetch_bybit_rich_klines_paginated(
                symbol,
                interval=interval,
                target_bars=target_bars,
                http_get_json=http_get_json,
            )
        elif v == "okx":
            bars, src = _fetch_okx_rich_klines_paginated(
                symbol,
                interval=interval,
                target_bars=target_bars,
                http_get_json=http_get_json,
            )
        elif http_get_json is None:
            bars, src = _fetch_crypto_omni_adapter_klines(v, symbol, interval=interval, target_bars=target_bars)
        else:
            bars, src = [], "unavailable"
        if bars:
            return bars, src
    return [], "unavailable"


def _to_okx_swap_inst_id(symbol: str) -> str:
    """将 BTCUSDT 标准化为 OKX 永续合约标识 BTC-USDT-SWAP。"""
    s = str(symbol or "").strip().upper().replace("/", "").replace("-", "")
    for quote in ("USDT", "USDC", "USD"):
        if s.endswith(quote) and len(s) > len(quote):
            return f"{s[: -len(quote)]}-{quote}-SWAP"
    return f"{s}-USDT-SWAP"


def infer_funding_interval_sec(funding_pts: Sequence[tuple[int, float]]) -> int:
    """从相邻资金费结算时间戳自动推断合约真实结算周期（支持 1h/2h/4h/8h，默认 8h=28800s）。"""
    if not funding_pts or len(funding_pts) < 2:
        return 28_800
    allowed = (3600, 7200, 14400, 28800)
    votes: dict[int, int] = {}
    recent = funding_pts[-32:]
    for i in range(1, len(recent)):
        dt = int(recent[i][0]) - int(recent[i - 1][0])
        if dt <= 0:
            continue
        nearest = min(allowed, key=lambda c: abs(dt - c))
        if abs(dt - nearest) <= 600:
            votes[nearest] = votes.get(nearest, 0) + 1
    if not votes:
        return 28_800
    return max(votes.items(), key=lambda kv: (kv[1], kv[0]))[0]


def _fetch_binance_funding_history(
    symbol: str,
    *,
    start_ts: int,
    end_ts: int,
    max_pages: int = 12,
    http_get_json: Callable[[str, float], Any] | None = None,
) -> list[tuple[int, float]]:
    """按时间戳向前翻页拉取 Binance USD-M 永续真实历史资金费率（突破单次 1000 条限制）。"""
    getter = http_get_json or _http_get_json
    sym = str(symbol or "").strip().upper()
    pts_map: dict[int, float] = {}
    cursor_end_ms = max(0, int(end_ts)) * 1000 if end_ts > 0 else 0
    for _ in range(max(1, int(max_pages))):
        params: dict[str, Any] = {"symbol": sym, "limit": 1000}
        if cursor_end_ms > 0:
            params["endTime"] = cursor_end_ms
        if start_ts > 0:
            params["startTime"] = int(start_ts) * 1000
        url = f"https://fapi.binance.com/fapi/v1/fundingRate?{urllib.parse.urlencode(params)}"
        try:
            rows = getter(url, 6.0)
        except Exception:
            break
        if not isinstance(rows, list) or not rows:
            break
        earliest_ms: int | None = None
        for r in rows:
            try:
                ts_ms = int(float(r.get("fundingTime", 0)))
                fr = float(r.get("fundingRate", 0.0))
            except (TypeError, ValueError):
                continue
            if ts_ms > 0:
                pts_map[ts_ms // 1000] = fr
                if earliest_ms is None or ts_ms < earliest_ms:
                    earliest_ms = ts_ms
        if earliest_ms is None or len(rows) < 1000:
            break
        if start_ts > 0 and (earliest_ms // 1000) <= start_ts:
            break
        cursor_end_ms = earliest_ms - 1
    return sorted(pts_map.items(), key=lambda x: x[0])


def _fetch_bybit_funding_history(
    symbol: str,
    *,
    start_ts: int,
    end_ts: int,
    max_pages: int = 6,
    http_get_json: Callable[[str, float], Any] | None = None,
) -> list[tuple[int, float]]:
    """通过免 451 的 Bybit V5 公开线性永续接口分页拉取真实 8h 资金费率历史。"""
    getter = http_get_json or _http_get_json
    sym = str(symbol or "").strip().upper()
    pts_map: dict[int, float] = {}
    cursor_end_ms = max(0, int(end_ts)) * 1000 if end_ts > 0 else 0
    for _ in range(max(1, int(max_pages))):
        params: dict[str, Any] = {"category": "linear", "symbol": sym, "limit": 200}
        if cursor_end_ms > 0:
            params["endTime"] = cursor_end_ms
        url = f"https://api.bybit.com/v5/market/funding/history?{urllib.parse.urlencode(params)}"
        try:
            payload = getter(url, 6.0)
        except Exception:
            break
        if not isinstance(payload, dict) or int(payload.get("retCode", -1)) != 0:
            break
        rows = ((payload.get("result") or {}).get("list")) or []
        if not rows:
            break
        earliest_ms: int | None = None
        for r in rows:
            try:
                ts_ms = int(float(r.get("fundingRateTimestamp", 0)))
                fr = float(r.get("fundingRate", 0.0))
            except (TypeError, ValueError):
                continue
            if ts_ms > 0:
                pts_map[ts_ms // 1000] = fr
                if earliest_ms is None or ts_ms < earliest_ms:
                    earliest_ms = ts_ms
        if earliest_ms is None or len(rows) < 200:
            break
        if start_ts > 0 and (earliest_ms // 1000) <= start_ts:
            break
        cursor_end_ms = earliest_ms - 1
        time.sleep(0.03)
    return sorted(pts_map.items(), key=lambda x: x[0])


def _fetch_bybit_oi_history(
    symbol: str,
    interval: str,
    *,
    start_ts: int,
    max_pages: int = 24,
    http_get_json: Callable[[str, float], Any] | None = None,
) -> list[tuple[int, float, float]]:
    """通过免 451 的 Bybit V5 公开线性永续接口分页拉取真实历史持仓量 (Open Interest)。"""
    getter = http_get_json or _http_get_json
    sym = str(symbol or "").strip().upper()
    iv_bybit = _BYBIT_OI_INTERVAL_MAP.get(str(interval or "1h").lower(), "1h")
    pts_map: dict[int, float] = {}
    cursor = ""
    for _ in range(max(1, int(max_pages))):
        params: dict[str, Any] = {
            "category": "linear",
            "symbol": sym,
            "intervalTime": iv_bybit,
            "limit": 200,
        }
        if cursor:
            params["cursor"] = cursor
        url = f"https://api.bybit.com/v5/market/open-interest?{urllib.parse.urlencode(params)}"
        try:
            payload = getter(url, 6.0)
        except Exception:
            break
        if not isinstance(payload, dict) or int(payload.get("retCode", -1)) != 0:
            break
        res = payload.get("result") or {}
        rows = res.get("list") or []
        if not rows:
            break
        earliest_ts: int | None = None
        for r in rows:
            try:
                ts = int(float(r.get("timestamp", 0)) // 1000)
                oi = float(r.get("openInterest", 0.0))
            except (TypeError, ValueError):
                continue
            if ts > 0 and oi > 0.0:
                pts_map[ts] = oi
                if earliest_ts is None or ts < earliest_ts:
                    earliest_ts = ts
        next_cursor = str(res.get("nextPageCursor") or "").strip()
        if not next_cursor or next_cursor == cursor or len(rows) < 200:
            break
        if start_ts > 0 and earliest_ts is not None and earliest_ts <= start_ts:
            break
        cursor = next_cursor
        time.sleep(0.03)
    return [(ts, oi, 0.0) for ts, oi in sorted(pts_map.items(), key=lambda x: x[0])]


def _fetch_okx_funding_history(
    symbol: str,
    *,
    start_ts: int,
    max_pages: int = 6,
    http_get_json: Callable[[str, float], Any] | None = None,
) -> list[tuple[int, float]]:
    """OKX V5 公开永续资金费率历史（Bybit 不可用时的免 451 二级兜底）。"""
    getter = http_get_json or _http_get_json
    inst_id = _to_okx_swap_inst_id(symbol)
    pts_map: dict[int, float] = {}
    after_ms = ""
    for _ in range(max(1, int(max_pages))):
        params: dict[str, Any] = {"instId": inst_id, "limit": 100}
        if after_ms:
            params["after"] = after_ms
        url = f"https://www.okx.com/api/v5/public/funding-rate-history?{urllib.parse.urlencode(params)}"
        try:
            payload = getter(url, 6.0)
        except Exception:
            break
        if not isinstance(payload, dict) or str(payload.get("code", "")) != "0":
            break
        rows = payload.get("data") or []
        if not rows:
            break
        earliest_ms: int | None = None
        for r in rows:
            try:
                ts_ms = int(float(r.get("fundingTime", 0)))
                fr = float(r.get("realizedRate") or r.get("fundingRate") or 0.0)
            except (TypeError, ValueError):
                continue
            if ts_ms > 0:
                pts_map[ts_ms // 1000] = fr
                if earliest_ms is None or ts_ms < earliest_ms:
                    earliest_ms = ts_ms
        if earliest_ms is None or len(rows) < 100:
            break
        if start_ts > 0 and (earliest_ms // 1000) <= start_ts:
            break
        after_ms = str(earliest_ms)
        time.sleep(0.03)
    return sorted(pts_map.items(), key=lambda x: x[0])


def _fetch_okx_oi_history(
    symbol: str,
    interval: str,
    *,
    http_get_json: Callable[[str, float], Any] | None = None,
) -> list[tuple[int, float, float]]:
    """OKX V5 公开合约持仓量历史（Bybit 不可用时的免 451 二级兜底）。"""
    getter = http_get_json or _http_get_json
    inst_id = _to_okx_swap_inst_id(symbol)
    period = _OKX_OI_PERIOD_MAP.get(str(interval or "1h").lower(), "1H")
    url = (
        "https://www.okx.com/api/v5/rubik/stat/contracts/open-interest-history"
        f"?{urllib.parse.urlencode({'instId': inst_id, 'period': period, 'limit': 100})}"
    )
    pts: list[tuple[int, float, float]] = []
    try:
        payload = getter(url, 6.0)
        if isinstance(payload, dict) and str(payload.get("code", "")) == "0":
            for r in payload.get("data") or []:
                if not isinstance(r, (list, tuple)) or len(r) < 3:
                    continue
                ts = int(float(r[0]) // 1000)
                oi = float(r[2]) if float(r[2]) > 0 else float(r[1])
                oi_usd = float(r[3]) if len(r) >= 4 else 0.0
                if ts > 0 and oi > 0.0:
                    pts.append((ts, oi, oi_usd))
            pts.sort(key=lambda x: x[0])
    except Exception:
        pass
    return pts


def fetch_crypto_live_derivatives_snapshot(
    symbols: Sequence[str],
    *,
    preferred_venue: str | None = None,
    http_get_json: Callable[[str, float], Any] | None = None,
) -> dict[str, dict[str, Any]]:
    """并发拉取实时永续资金费率与持仓量快照（按当前活跃加密所优先，其余官方所自动容灾）。"""
    getter = http_get_json or _http_get_json
    syms = [str(s).strip().upper() for s in symbols if str(s).strip()]
    venue = _resolve_active_crypto_venue(preferred_venue)
    if venue == "okx":
        order = ("okx", "bybit", "binance")
    elif venue == "binance":
        order = ("binance", "bybit", "okx")
    else:
        order = ("bybit", "okx", "binance")

    def _one(sym: str) -> tuple[str, dict[str, Any]]:
        for src_v in order:
            if src_v == "binance":
                try:
                    u_fr = f"https://fapi.binance.com/fapi/v1/premiumIndex?{urllib.parse.urlencode({'symbol': sym})}"
                    p_fr = getter(u_fr, 3.5)
                    if isinstance(p_fr, dict) and p_fr.get("lastFundingRate") is not None:
                        fr = float(p_fr.get("lastFundingRate") or 0.0)
                        mark = float(p_fr.get("markPrice") or 0.0)
                        oi_val = 0.0
                        try:
                            u_oi = f"https://fapi.binance.com/fapi/v1/openInterest?{urllib.parse.urlencode({'symbol': sym})}"
                            p_oi = getter(u_oi, 3.5)
                            if isinstance(p_oi, dict):
                                oi_val = float(p_oi.get("openInterest") or 0.0)
                        except Exception:
                            pass
                        return sym, {
                            "funding_rate": fr,
                            "oi": oi_val,
                            "oi_usd": oi_val * mark if mark > 0 else 0.0,
                            "source": "binance_fapi",
                        }
                except Exception:
                    pass
            elif src_v == "bybit":
                try:
                    url = f"https://api.bybit.com/v5/market/tickers?{urllib.parse.urlencode({'category': 'linear', 'symbol': sym})}"
                    payload = getter(url, 4.0)
                    if isinstance(payload, dict) and int(payload.get("retCode", -1)) == 0:
                        rows = ((payload.get("result") or {}).get("list")) or []
                        if rows:
                            r0 = rows[0]
                            return sym, {
                                "funding_rate": float(r0.get("fundingRate") or 0.0),
                                "oi": float(r0.get("openInterest") or 0.0),
                                "oi_usd": float(r0.get("openInterestValue") or 0.0),
                                "source": "bybit_v5",
                            }
                except Exception:
                    pass
            elif src_v == "okx":
                try:
                    inst_id = _to_okx_swap_inst_id(sym)
                    url = f"https://www.okx.com/api/v5/public/funding-rate?{urllib.parse.urlencode({'instId': inst_id})}"
                    payload = getter(url, 4.0)
                    if isinstance(payload, dict) and str(payload.get("code", "")) == "0":
                        rows = payload.get("data") or []
                        if rows:
                            oi_val = 0.0
                            oi_usd = 0.0
                            try:
                                u_oi = f"https://www.okx.com/api/v5/public/open-interest?{urllib.parse.urlencode({'instType': 'SWAP', 'instId': inst_id})}"
                                p_oi = getter(u_oi, 3.5)
                                if isinstance(p_oi, dict) and str(p_oi.get("code", "")) == "0":
                                    oi_rows = p_oi.get("data") or []
                                    if oi_rows:
                                        oi_val = float(oi_rows[0].get("oiCcy") or oi_rows[0].get("oi") or 0.0)
                                        oi_usd = float(oi_rows[0].get("oiUsd") or 0.0)
                            except Exception:
                                pass
                            return sym, {
                                "funding_rate": float(rows[0].get("fundingRate") or 0.0),
                                "oi": oi_val,
                                "oi_usd": oi_usd,
                                "source": "okx_v5",
                            }
                except Exception:
                    pass
        return sym, {"funding_rate": 0.0, "oi": 0.0, "oi_usd": 0.0, "source": "unavailable"}

    out: dict[str, dict[str, Any]] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(6, max(1, len(syms)))) as pool:
        futs = [pool.submit(_one, s) for s in syms]
        for fut in futs:
            try:
                s, info = fut.result(timeout=6.0)
                if info.get("source") != "unavailable":
                    out[s] = info
            except Exception:
                continue
    return out


def _enrich_crypto_derivatives_fields(
    symbol: str,
    interval: str,
    bars: list[dict[str, Any]],
    *,
    preferred_venue: str | None = None,
    http_get_json: Callable[[str, float], Any] | None = None,
    prefer_fapi: bool = True,
) -> list[dict[str, Any]]:
    """为 Crypto K 线严格因果前向对齐真实历史持仓量（OI）、资金费率（Funding Rate）与多空比。

    按当前激活加密平台优先（Binance fapi / Bybit V5 / OKX V5），主所不可达时自动跨所官方容灾。
    """
    if not bars:
        return bars
    getter = http_get_json or _http_get_json
    sym = symbol.upper()
    period = interval if interval in {"5m", "15m", "30m", "1h", "2h", "4h", "6h", "12h", "1d"} else "15m"
    start_ts = int(bars[0].get("t") or 0)
    end_ts = int(bars[-1].get("t") or 0)
    span_hours = max(1.0, (end_ts - start_ts) / 3600.0)
    need_fr_pages = max(1, min(24, int(math.ceil((span_hours / 4.0 + 16.0) / 200.0))))
    need_fr_pages_okx = max(1, min(36, int(math.ceil((span_hours / 4.0 + 16.0) / 100.0))))
    need_oi_pages = max(1, min(36, int(math.ceil((len(bars) + 24) / 200.0))))

    venue = _resolve_active_crypto_venue(preferred_venue)
    if venue == "bybit":
        deriv_order = ("bybit", "binance", "okx")
    elif venue == "okx":
        deriv_order = ("okx", "bybit", "binance")
    else:
        deriv_order = ("binance", "bybit", "okx")

    deriv_sources: list[str] = []

    # 1) 历史资金费率（按当前活跃平台优先）
    funding_pts: list[tuple[int, float]] = []
    for dv in deriv_order:
        if dv == "binance":
            if not prefer_fapi:
                continue
            funding_pts = _fetch_binance_funding_history(
                sym, start_ts=start_ts, end_ts=end_ts, max_pages=max(1, min(12, need_fr_pages)), http_get_json=getter
            )
            if funding_pts:
                deriv_sources.append("binance_fapi")
                break
        elif dv == "bybit":
            funding_pts = _fetch_bybit_funding_history(
                sym, start_ts=start_ts, end_ts=end_ts, max_pages=need_fr_pages, http_get_json=getter
            )
            if funding_pts:
                deriv_sources.append("bybit_v5")
                break
        elif dv == "okx":
            funding_pts = _fetch_okx_funding_history(
                sym, start_ts=start_ts, max_pages=need_fr_pages_okx, http_get_json=getter
            )
            if funding_pts:
                deriv_sources.append("okx_v5")
                break
    inferred_iv_sec = infer_funding_interval_sec(funding_pts)

    # 2) 历史持仓量 OI（按当前活跃平台优先；仅当主所为空或早期历史被截断如 Binance 30 天上限时才跨所补齐）
    span_ts = max(1, end_ts - start_ts)
    oi_earliest_cutoff = start_ts + int(0.35 * span_ts)

    def _is_oi_sufficient(pts_map: dict[int, tuple[float, float]]) -> bool:
        if not pts_map:
            return False
        return min(pts_map) <= oi_earliest_cutoff

    def _fetch_venue_oi(dv: str) -> tuple[list[tuple[int, float, float]], str]:
        if dv == "binance":
            if not prefer_fapi:
                return [], ""
            pts_bin: list[tuple[int, float, float]] = []
            try:
                url = f"https://fapi.binance.com/futures/data/openInterestHist?{urllib.parse.urlencode({'symbol': sym, 'period': period, 'limit': 500})}"
                rows = getter(url, 6.0)
                if isinstance(rows, list):
                    for r in rows:
                        ts = int(float(r.get("timestamp", 0)) / 1000.0)
                        oi = float(r.get("sumOpenInterest", 0.0))
                        oi_usd = float(r.get("sumOpenInterestValue", 0.0))
                        if ts > 0 and oi > 0:
                            pts_bin.append((ts, oi, oi_usd))
                    pts_bin.sort(key=lambda x: x[0])
            except Exception:
                return [], ""
            return pts_bin, "binance_fapi"
        if dv == "bybit":
            pts_byb = _fetch_bybit_oi_history(
                sym, period, start_ts=start_ts, max_pages=need_oi_pages, http_get_json=getter
            )
            return pts_byb, "bybit_v5"
        if dv == "okx":
            pts_okx = _fetch_okx_oi_history(sym, period, http_get_json=getter)
            return pts_okx, "okx_v5"
        return [], ""

    merged_oi: dict[int, tuple[float, float]] = {}
    covered_ranges: list[tuple[int, int]] = []
    oi_primary_tag = ""
    for dv in deriv_order:
        cand_pts, src_tag = _fetch_venue_oi(dv)
        if not cand_pts:
            continue
        if not merged_oi:
            for ts, oi_val, oi_usd_val in cand_pts:
                merged_oi[ts] = (oi_val, oi_usd_val)
            covered_ranges.append((cand_pts[0][0], cand_pts[-1][0]))
            oi_primary_tag = src_tag
            if src_tag and src_tag not in deriv_sources:
                deriv_sources.append(src_tag)
        else:
            cand_map = {ts: (oi_val, oi_usd_val) for ts, oi_val, oi_usd_val in cand_pts}
            cur_min_ts = min(merged_oi)
            cur_max_ts = max(merged_oi)
            # 若次所自身已提供覆盖更早且同样触达最新窗口的完整单所连续序列（例如 Bybit V5 全 750 天 OI，
            # 而主所 Binance API 仅限近 30 天），必须整体采用单所同口径连续序列，严禁在 30 天接缝处
            # 把两家交易所不同绝对规模的 OI 生硬拼接（否则会在 OOS 窗口制造 2x~4x 虚假跨所量纲台阶）！
            if (
                _is_oi_sufficient(cand_map)
                and cand_pts[0][0] < cur_min_ts
                and cand_pts[-1][0] >= cur_max_ts - 86_400
            ):
                merged_oi = cand_map
                covered_ranges = [(cand_pts[0][0], cand_pts[-1][0])]
                if oi_primary_tag and oi_primary_tag in deriv_sources and oi_primary_tag != src_tag:
                    # 仅保留真实构成 OI/FR 的溯源标签，追加单所 OI 标签
                    pass
                if src_tag and src_tag not in deriv_sources:
                    deriv_sources.append(src_tag)
                break

            added_ts: list[int] = []
            for ts, oi_val, oi_usd_val in cand_pts:
                if ts in merged_oi:
                    continue
                if any(r_min <= ts <= r_max for r_min, r_max in covered_ranges):
                    continue
                merged_oi[ts] = (oi_val, oi_usd_val)
                added_ts.append(ts)
            if added_ts:
                covered_ranges.append((min(added_ts), max(added_ts)))
                if src_tag and src_tag not in deriv_sources:
                    deriv_sources.append(src_tag)
        if _is_oi_sufficient(merged_oi):
            break

    oi_pts: list[tuple[int, float, float]] = [
        (ts, pair[0], pair[1]) for ts, pair in sorted(merged_oi.items(), key=lambda x: x[0])
    ]

    # 3) 主动买卖多空比（仅活跃源为 Binance 且 fapi 可达时拉取，避免选 Bybit/OKX 时跨所误打 Binance）
    ls_pts: list[tuple[int, float]] = []
    if venue == "binance" and prefer_fapi:
        try:
            url = f"https://fapi.binance.com/futures/data/takerlongshortRatio?{urllib.parse.urlencode({'symbol': sym, 'period': period, 'limit': 500})}"
            rows = getter(url, 6.0)
            if isinstance(rows, list):
                for r in rows:
                    ts = int(float(r.get("timestamp", 0)) / 1000.0)
                    ratio = float(r.get("buySellRatio", 1.0))
                    if ts > 0 and ratio > 0:
                        ls_pts.append((ts, ratio))
                ls_pts.sort(key=lambda x: x[0])
        except Exception:
            pass

    # 严格因果前向填充（绝不拿未来时间戳覆盖过去 K 线）
    fi = 0
    oi_i = 0
    ls_i = 0
    cur_fr = 0.0
    cur_oi, cur_oi_usd = 0.0, 0.0
    cur_ls = 1.0
    deriv_tag = "+".join(deriv_sources) if deriv_sources else "none"

    for b in bars:
        t = int(b["t"])
        while fi < len(funding_pts) and funding_pts[fi][0] <= t:
            cur_fr = funding_pts[fi][1]
            fi += 1
        while oi_i < len(oi_pts) and oi_pts[oi_i][0] <= t:
            cur_oi, cur_oi_usd = oi_pts[oi_i][1], oi_pts[oi_i][2]
            oi_i += 1
        while ls_i < len(ls_pts) and ls_pts[ls_i][0] <= t:
            cur_ls = ls_pts[ls_i][1]
            ls_i += 1
        b["funding_rate"] = cur_fr
        b["funding_interval_sec"] = inferred_iv_sec
        b["oi"] = cur_oi
        b["oi_usd"] = cur_oi_usd if cur_oi_usd > 0.0 else (cur_oi * float(b.get("c") or 0.0))
        b["taker_ls_ratio"] = cur_ls
        b["derivs_source"] = deriv_tag
    return bars


def _norm_cdf_scalar(z: float) -> float:
    return 0.5 * (1.0 + math.erf(max(-6.0, min(6.0, z)) / math.sqrt(2.0)))


def _fetch_yahoo_raw_bars(
    symbol: str,
    y_interval: str,
    y_range: str,
    *,
    http_get_json: Callable[[str, float], Any] | None = None,
) -> list[dict[str, Any]]:
    getter = http_get_json or _http_get_json
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(symbol)}?interval={y_interval}&range={y_range}"
    try:
        payload = getter(url, 8.0)
        res = ((payload or {}).get("chart") or {}).get("result") or []
        if not res:
            return []
        node = res[0]
        ts_list = node.get("timestamp") or []
        q = (((node.get("indicators") or {}).get("quote") or [{}])[0]) or {}
        os_, hs_, ls_, cs_, vs_ = q.get("open") or [], q.get("high") or [], q.get("low") or [], q.get("close") or [], q.get("volume") or []
        out: list[dict[str, Any]] = []
        for i, t_raw in enumerate(ts_list):
            if i >= len(cs_) or cs_[i] is None:
                continue
            c = float(cs_[i])
            if c <= 0:
                continue
            o = float(os_[i]) if i < len(os_) and os_[i] is not None else c
            h = float(hs_[i]) if i < len(hs_) and hs_[i] is not None else max(o, c)
            l = float(ls_[i]) if i < len(ls_) and ls_[i] is not None else min(o, c)
            v = float(vs_[i]) if i < len(vs_) and vs_[i] is not None else 0.0
            out.append({"t": int(t_raw), "o": o, "h": max(h, o, c), "l": min(l, o, c), "c": c, "v": max(0.0, v)})
        return out
    except Exception:
        return []


def _bvc_classify_subbars(sub_bars: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """按 López de Prado Bulk Volume Classification (BVC) 将高频子柱成交量拆分为主动买/卖量。"""
    if not sub_bars:
        return []
    dp = np.array([float(b["c"]) - float(b["o"]) for b in sub_bars], dtype=np.float64)
    # 滚动波动尺度（严格因果，只用过去 20 根子柱）
    out: list[dict[str, Any]] = []
    for i, b in enumerate(sub_bars):
        lo_i = max(0, i - 19)
        seg = dp[lo_i : i + 1]
        sigma = float(np.std(seg)) if seg.size >= 4 else 0.0
        hl = max(0.0, float(b["h"]) - float(b["l"]))
        scale = max(sigma, hl * 0.35, float(b["c"]) * 0.00035, 1e-6)
        delta_p = float(b["c"]) - float(b["o"])
        if abs(delta_p) < 1e-9 and i > 0:
            delta_p = float(b["c"]) - float(sub_bars[i - 1]["c"])
        z = delta_p / scale
        buy_prob = max(0.06, min(0.94, _norm_cdf_scalar(z)))
        vol = max(0.0, float(b.get("v") or 0.0))
        c = float(b["c"])
        buy_v = vol * buy_prob
        sell_v = max(0.0, vol - buy_v)
        item = dict(b)
        item["tbv"] = buy_v
        item["tbqv"] = buy_v * c
        item["sell_v"] = sell_v
        out.append(item)
    return out


def _aggregate_bvc_subbars(
    sub_bars: Sequence[dict[str, Any]],
    interval: str,
    *,
    source: str,
) -> list[dict[str, Any]]:
    """将带 BVC 主动买卖分类的高频子柱重采样为目标周期的富微结构 K 线。"""
    if not sub_bars:
        return []
    step = _INTERVAL_SEC.get(interval, 900)
    classified = _bvc_classify_subbars(sub_bars)
    buckets: dict[int, list[dict[str, Any]]] = {}
    for b in classified:
        bt = (int(b["t"]) // step) * step
        buckets.setdefault(bt, []).append(b)

    out: list[dict[str, Any]] = []
    for bt in sorted(buckets.keys()):
        grp = buckets[bt]
        o = float(grp[0]["o"])
        c = float(grp[-1]["c"])
        h = max(float(x["h"]) for x in grp)
        l = min(float(x["l"]) for x in grp)
        v = sum(float(x["v"]) for x in grp)
        qv = sum(float(x["v"]) * float(x["c"]) for x in grp)
        tbv = sum(float(x["tbv"]) for x in grp)
        tbqv = sum(float(x["tbqv"]) for x in grp)
        sell_v = sum(float(x["sell_v"]) for x in grp)
        # 活跃脉冲数（子柱切片数 + 成交量开方笔数代理，确保反映盘中真实微观密度）
        active_n = max(len(grp) * 15, int(round(math.sqrt(max(v, 1.0)) * 0.9)))
        ls_ratio = max(0.15, min(6.5, tbv / max(sell_v, 1e-6))) if v > 0 else 1.0
        out.append({
            "t": bt,
            "o": o,
            "h": max(h, o, c),
            "l": min(l, o, c),
            "c": c,
            "v": max(0.0, v),
            "qv": max(0.0, qv),
            "n": active_n,
            "tbv": max(0.0, min(v, tbv)),
            "tbqv": max(0.0, min(qv, tbqv)) if qv > 0 else max(0.0, tbqv),
            "oi": 0.0,
            "oi_usd": 0.0,
            "funding_rate": 0.0,
            "taker_ls_ratio": round(ls_ratio, 4),
            "source": source,
        })
    return out


_SCHWAB_CLIENT_LOCK = threading.Lock()
_SCHWAB_CLIENT_CACHE: Any | None = None
_SCHWAB_UNAVAILABLE_UNTIL: float = 0.0
_TRADFI_BROKER_LOCK = threading.Lock()
_TRADFI_BROKER_CACHE: dict[str, Any] = {}
_TRADFI_BROKER_UNAVAILABLE_UNTIL: dict[str, float] = {}


def _bars_to_warehouse_dicts(raw_bars: Sequence[Any]) -> list[dict[str, Any]]:
    """将券商适配器返回的 Bar 对象统一转为研究仓 dict 列表（兼容 timestamp 与历史 ts 属性）。"""
    out: list[dict[str, Any]] = []
    for b in raw_bars or []:
        raw_t = getattr(b, "timestamp", None)
        if raw_t is None:
            raw_t = getattr(b, "ts", None)
        if raw_t is None:
            continue
        ts = int(raw_t.timestamp()) if hasattr(raw_t, "timestamp") else int(raw_t)
        c = float(getattr(b, "close", 0.0) or 0.0)
        if c <= 0:
            continue
        out.append({
            "t": ts,
            "o": float(getattr(b, "open", c) or c),
            "h": float(getattr(b, "high", c) or c),
            "l": float(getattr(b, "low", c) or c),
            "c": c,
            "v": max(0.0, float(getattr(b, "volume", 0.0) or 0.0)),
        })
    out.sort(key=lambda x: x["t"])
    return out


def _get_cached_schwab_client() -> Any | None:
    """获取进程级复用的嘉信客户端；未配置/令牌失效时短冷却避免 12 线程重复试错。"""
    global _SCHWAB_CLIENT_CACHE, _SCHWAB_UNAVAILABLE_UNTIL
    now_m = time.monotonic()
    with _SCHWAB_CLIENT_LOCK:
        if _SCHWAB_CLIENT_CACHE is not None:
            return _SCHWAB_CLIENT_CACHE
        if now_m < _SCHWAB_UNAVAILABLE_UNTIL:
            return None
        try:
            from quant_system.broker.schwab_client import SchwabClient

            sc = SchwabClient()
            _SCHWAB_CLIENT_CACHE = sc
            return sc
        except Exception:
            _SCHWAB_UNAVAILABLE_UNTIL = now_m + 30.0
            return None


def _try_fetch_schwab_bars(
    symbol: str,
    *,
    frequency_minutes: int = 5,
    days: int = 60,
    schwab_client: Any | None = None,
) -> list[dict[str, Any]]:
    """使用嘉信官方历史接口拉取 1/5/10/15/30m 分钟级 K 线（未配置或异常时安全返回空）。"""
    sc = schwab_client if schwab_client is not None else _get_cached_schwab_client()
    if sc is None:
        return []
    try:
        from datetime import timedelta

        end = datetime.now(timezone.utc)
        start = end - timedelta(days=max(1, int(days)))
        if int(frequency_minutes) == 1:
            raw_bars = sc.minute_bars(symbol.upper(), start, end)
        elif hasattr(sc, "intraday_bars"):
            raw_bars = sc.intraday_bars(symbol.upper(), start, end, frequency_minutes=int(frequency_minutes))
        else:
            return []
        return _bars_to_warehouse_dicts(raw_bars)
    except Exception:
        return []


def _try_fetch_schwab_daily_bars(
    symbol: str,
    *,
    days: int = 3650,
    schwab_client: Any | None = None,
) -> list[dict[str, Any]]:
    """使用嘉信官方日线接口拉取多年日线历史。"""
    sc = schwab_client if schwab_client is not None else _get_cached_schwab_client()
    if sc is None:
        return []
    try:
        from datetime import timedelta

        end = datetime.now(timezone.utc)
        start = end - timedelta(days=max(30, int(days)))
        raw_bars = sc.daily_bars(symbol.upper(), start, end)
        return _bars_to_warehouse_dicts(raw_bars)
    except Exception:
        return []


def _try_fetch_schwab_1m_bars(
    symbol: str,
    days: int = 10,
    *,
    schwab_client: Any | None = None,
) -> list[dict[str, Any]]:
    """尝试使用本机已认证的嘉信 Schwab 实时接口拉取 1m 高频 K 线（修复 Bar.timestamp 读取）。"""
    return _try_fetch_schwab_bars(symbol, frequency_minutes=1, days=days, schwab_client=schwab_client)


def _get_cached_tradfi_broker_client(venue: str) -> Any | None:
    """获取进程级复用的美股券商客户端（Schwab / IBKR / Alpaca / Tradier），不可用时短冷却避免重复试错。"""
    v = str(venue or "").strip().lower()
    if v == "schwab":
        return _get_cached_schwab_client()
    if v not in {"ibkr", "alpaca", "tradier"}:
        return None
    now_m = time.monotonic()
    with _TRADFI_BROKER_LOCK:
        cached = _TRADFI_BROKER_CACHE.get(v)
        if cached is not None:
            return cached
        if now_m < float(_TRADFI_BROKER_UNAVAILABLE_UNTIL.get(v, 0.0)):
            return None
        try:
            cli: Any = None
            if v == "ibkr":
                from quant_system.venues.ibkr_client import IBKRClient

                cli = IBKRClient()
            elif v == "alpaca":
                from quant_system.venues.alpaca_client import AlpacaClient

                cli = AlpacaClient()
            elif v == "tradier":
                from quant_system.venues.tradier_client import TradierClient

                cli = TradierClient()
            if cli is not None:
                _TRADFI_BROKER_CACHE[v] = cli
                return cli
        except Exception:
            _TRADFI_BROKER_UNAVAILABLE_UNTIL[v] = now_m + 30.0
            return None
    return None


def _try_fetch_tradfi_broker_bars(
    venue: str,
    symbol: str,
    *,
    frequency_minutes: int = 5,
    days: int = 60,
    broker_client: Any | None = None,
) -> list[dict[str, Any]]:
    """统一通过指定美股券商（Schwab / IBKR / Alpaca / Tradier）拉取盘中分钟级官方 K 线。"""
    cli = broker_client if broker_client is not None else _get_cached_tradfi_broker_client(venue)
    if cli is None:
        return []
    try:
        from datetime import timedelta

        end = datetime.now(timezone.utc)
        start = end - timedelta(days=max(1, int(days)))
        if int(frequency_minutes) == 1:
            raw_bars = cli.minute_bars(symbol.upper(), start, end)
        elif hasattr(cli, "intraday_bars"):
            raw_bars = cli.intraday_bars(symbol.upper(), start, end, frequency_minutes=int(frequency_minutes))
        else:
            return []
        return _bars_to_warehouse_dicts(raw_bars)
    except Exception:
        return []


def _try_fetch_tradfi_broker_daily_bars(
    venue: str,
    symbol: str,
    *,
    days: int = 3650,
    broker_client: Any | None = None,
) -> list[dict[str, Any]]:
    """统一通过指定美股券商（Schwab / IBKR / Alpaca / Tradier）拉取官方日线历史。"""
    cli = broker_client if broker_client is not None else _get_cached_tradfi_broker_client(venue)
    if cli is None:
        return []
    try:
        from datetime import timedelta

        end = datetime.now(timezone.utc)
        start = end - timedelta(days=max(30, int(days)))
        raw_bars = cli.daily_bars(symbol.upper(), start, end)
        return _bars_to_warehouse_dicts(raw_bars)
    except Exception:
        return []


def _try_fetch_active_tradfi_1m_bars(
    symbol: str,
    days: int = 7,
    *,
    preferred_venue: str | None = None,
    broker_client: Any | None = None,
) -> tuple[list[dict[str, Any]], str]:
    """按用户当前活跃美股券商优先拉取 1m 高频官方 K 线（供 Footprint 逐笔微结构复用）。"""
    active = _resolve_active_tradfi_venue(preferred_venue)
    order = [active] + [v for v in ("schwab",) if v != active]
    for idx, v in enumerate(order):
        cli = broker_client if (broker_client is not None and idx == 0) else None
        bars = _try_fetch_tradfi_broker_bars(v, symbol, frequency_minutes=1, days=days, broker_client=cli)
        if bars:
            return bars, f"{v}_1m_bvc"
    return [], ""


def _try_fetch_alt_tradfi_broker_bars(
    symbol: str,
    interval: str = "15m",
) -> tuple[list[dict[str, Any]], str]:
    """当用户活跃美股渠道为 Alpaca / Tradier / IBKR 时，优先调用对应券商官方历史 K 线。"""
    venue = _resolve_active_tradfi_venue()
    if venue not in {"alpaca", "tradier", "ibkr"}:
        return [], ""
    if interval == "1d":
        bars = _try_fetch_tradfi_broker_daily_bars(venue, symbol, days=3650)
        return bars, (f"{venue}_1d_bvc" if bars else "")
    freq = 30 if interval == "1h" else 5
    days = 270 if interval == "1h" else 120
    bars = _try_fetch_tradfi_broker_bars(venue, symbol, frequency_minutes=freq, days=days)
    if bars:
        return bars, f"{venue}_{freq}m_bvc"
    bars_1m = _try_fetch_tradfi_broker_bars(venue, symbol, frequency_minutes=1, days=10)
    return bars_1m, (f"{venue}_1m_bvc" if bars_1m else "")


def _fetch_tradfi_macro_context(
    interval: str = "15m",
    *,
    http_get_json: Callable[[str, float], Any] | None = None,
    schwab_client: Any | None = None,
) -> tuple[list[tuple[int, float]], list[tuple[int, float]]]:
    """拉取美股隐含波动率 VIX 与 10Y 美债收益率 TNX（优先嘉信官方 $VIX/$TNX，缺失时兜底 Yahoo）。"""
    vix_bars: list[dict[str, Any]] = []
    tnx_bars: list[dict[str, Any]] = []
    if http_get_json is None or schwab_client is not None:
        if interval in {"5m", "15m"}:
            vix_bars = _try_fetch_schwab_bars("$VIX", frequency_minutes=15, days=60, schwab_client=schwab_client)
            tnx_bars = _try_fetch_schwab_bars("$TNX", frequency_minutes=15, days=60, schwab_client=schwab_client)
        elif interval == "1h":
            vix_bars = _try_fetch_schwab_bars("$VIX", frequency_minutes=30, days=270, schwab_client=schwab_client)
            tnx_bars = _try_fetch_schwab_bars("$TNX", frequency_minutes=30, days=270, schwab_client=schwab_client)
        else:
            vix_bars = _try_fetch_schwab_daily_bars("$VIX", days=3650, schwab_client=schwab_client)
            tnx_bars = _try_fetch_schwab_daily_bars("$TNX", days=3650, schwab_client=schwab_client)

    range_map = {"5m": "60d", "15m": "60d", "1h": "730d", "1d": "10y"}
    y_iv = "60m" if interval == "1h" else ("1d" if interval in {"4h", "1d"} else interval)
    rng = range_map.get(interval, "60d")
    if not vix_bars:
        vix_bars = _fetch_yahoo_raw_bars("^VIX", y_iv, rng, http_get_json=http_get_json)
    if not tnx_bars:
        tnx_bars = _fetch_yahoo_raw_bars("^TNX", y_iv, rng, http_get_json=http_get_json)
    vix_pts = [(int(b["t"]), float(b["c"])) for b in vix_bars if float(b["c"]) > 0]
    tnx_pts = [(int(b["t"]), float(b["c"])) for b in tnx_bars if float(b["c"]) > 0]
    return vix_pts, tnx_pts


def _enrich_tradfi_macro_fields(
    bars: list[dict[str, Any]],
    vix_pts: Sequence[tuple[int, float]],
    tnx_pts: Sequence[tuple[int, float]],
    *,
    interval: str | None = None,
) -> list[dict[str, Any]]:
    """将真实 VIX 隐含波动率与 TNX 美债收益率严格因果前向对齐至每根美股 K 线。

    防盘中前视规则（P1-14）：
    - 当美股盘中周期（15m/1h/4h 等）对齐日线级 VIX/TNX 时，日线收盘价在美东 16:00 才产生，
      必须严格滞后至次日开盘生效（macro_ts < bar_day_start，即仅使用前一日及更早收盘值），
      杜绝盘中提前 6.5 小时偷看当天 16:00 收盘 VIX/TNX；
    - 日线 1d 周期或高频盘中宏观序列对齐时保持同日/同刻 <= t 因果对齐。
    """
    if not bars:
        return bars

    def _to_sec(raw_ts: int) -> int:
        return raw_ts // 1000 if raw_ts > 10_000_000_000 else raw_ts

    def _min_pos_step(ts_seq: Sequence[int]) -> float | None:
        diffs = [
            b - a
            for a, b in zip(ts_seq[:-1], ts_seq[1:])
            if b > a
        ]
        return float(min(diffs)) if diffs else None

    bar_ts_sec = [_to_sec(int(b["t"])) for b in bars]
    norm_iv = str(interval or "").strip().lower()
    if norm_iv:
        is_intraday_bars = norm_iv in {"1m", "3m", "5m", "15m", "30m", "1h", "2h", "4h"}
    else:
        # 美股 4h 等盘中周期相邻步长会在同日(14400s)与隔夜(72000s)之间交替，中位数可 >= 43200s；
        # 只要存在同日内相邻步长 < 43200s（最小正步长 < 12h）即严格判定为盘中 K 线，日线 1d 最小步长恒 >= 86400s
        min_bar_step = _min_pos_step(bar_ts_sec)
        is_intraday_bars = bool(min_bar_step is not None and min_bar_step < 43_200.0)

    def _is_daily_macro(pts: Sequence[tuple[int, float]]) -> bool:
        if not pts:
            return False
        if len(pts) >= 2:
            pts_ts = sorted(_to_sec(int(p[0])) for p in pts)
            min_step = _min_pos_step(pts_ts)
            if min_step is not None:
                return min_step >= 43_200.0
        # 单点或同刻点：在盘中周期无法证明其为盘中实时快照，保守按日线前日收盘滞后处理
        return is_intraday_bars

    vix_sorted = sorted(((_to_sec(int(p[0])), float(p[1])) for p in vix_pts), key=lambda x: x[0])
    tnx_sorted = sorted(((_to_sec(int(p[0])), float(p[1])) for p in tnx_pts), key=lambda x: x[0])
    lag_vix_prev_day = is_intraday_bars and _is_daily_macro(vix_sorted)
    lag_tnx_prev_day = is_intraday_bars and _is_daily_macro(tnx_sorted)

    vi, ti = 0, 0
    cur_vix = 0.0
    cur_tnx = 0.0
    for b, t_sec in zip(bars, bar_ts_sec):
        bar_day_start = (t_sec // 86400) * 86400
        if lag_vix_prev_day:
            while vi < len(vix_sorted) and vix_sorted[vi][0] < bar_day_start:
                cur_vix = vix_sorted[vi][1]
                vi += 1
        else:
            while vi < len(vix_sorted) and vix_sorted[vi][0] <= t_sec:
                cur_vix = vix_sorted[vi][1]
                vi += 1

        if lag_tnx_prev_day:
            while ti < len(tnx_sorted) and tnx_sorted[ti][0] < bar_day_start:
                cur_tnx = tnx_sorted[ti][1]
                ti += 1
        else:
            while ti < len(tnx_sorted) and tnx_sorted[ti][0] <= t_sec:
                cur_tnx = tnx_sorted[ti][1]
                ti += 1

        if cur_vix > 0:
            b["oi"] = round(cur_vix, 4)
            b["oi_usd"] = round(cur_vix * float(b.get("qv") or 0.0) / 100.0, 2)
        if cur_tnx > 0:
            # CBOE $TNX/^TNX 报价为收益率百分比×10（如 4.35% 报 43.5），超过 15 按 /1000 还原真实小数年化利率
            tnx_ann_dec = (cur_tnx / 1000.0) if cur_tnx > 15.0 else (cur_tnx / 100.0)
            b["funding_rate"] = round(tnx_ann_dec / 252.0, 6)
    return bars


def _fetch_tradfi_deep_bars(
    symbol: str,
    interval: str = "15m",
    target_bars: int = 1500,
    *,
    vix_pts: Sequence[tuple[int, float]] | None = None,
    tnx_pts: Sequence[tuple[int, float]] | None = None,
    use_schwab_1m: bool = True,
    preferred_venue: str | None = None,
    broker_client: Any | None = None,
    http_get_json: Callable[[str, float], Any] | None = None,
    schwab_client: Any | None = None,
) -> tuple[list[dict[str, Any]], str]:
    """拉取美股非裸 K 富微结构历史：按当前活跃美股券商优先（Schwab / IBKR / Alpaca / Tradier），未授权时兜底 Yahoo。"""
    sym = symbol.upper()
    bars: list[dict[str, Any]] = []
    src = "yahoo_bvc_rich"
    allow_live_broker = (http_get_json is None) or (schwab_client is not None) or (broker_client is not None)

    # 构建美股券商尝试顺序：显式注入优先；否则以当前激活美股券商排第一，Schwab 作次级官方备选
    if broker_client is not None:
        primary_venue = _resolve_active_tradfi_venue(preferred_venue)
        venue_chain: list[tuple[str, Any | None]] = [(primary_venue, broker_client)]
    elif schwab_client is not None and not preferred_venue:
        venue_chain = [("schwab", schwab_client)]
    else:
        primary_venue = _resolve_active_tradfi_venue(preferred_venue)
        venue_chain = [(primary_venue, schwab_client if primary_venue == "schwab" else None)]
        if primary_venue != "schwab" and http_get_json is None:
            venue_chain.append(("schwab", schwab_client))

    if interval in {"15m", "5m"}:
        # 1) 全美股券商官方优先：优先 5m (120d) + 1m (10d) -> 100% 纯券商 BVC
        fallback_1m_bars: list[dict[str, Any]] = []
        fallback_1m_venue = ""
        if allow_live_broker:
            for v_name, v_cli in venue_chain:
                v_5m = _try_fetch_tradfi_broker_bars(v_name, sym, frequency_minutes=5, days=120, broker_client=v_cli)
                v_1m = (
                    _try_fetch_tradfi_broker_bars(v_name, sym, frequency_minutes=1, days=10, broker_client=v_cli)
                    if use_schwab_1m
                    else []
                )
                if v_5m:
                    bars_5m = _aggregate_bvc_subbars(v_5m, interval, source=f"{v_name}_5m_bvc")
                    if v_1m:
                        bars_1m = _aggregate_bvc_subbars(v_1m, interval, source=f"{v_name}_1m_bvc")
                        merged = {int(b["t"]): b for b in bars_5m}
                        for b in bars_1m:
                            merged[int(b["t"])] = b
                        bars = [merged[k] for k in sorted(merged.keys())]
                        src = f"{v_name}_1m_5m_bvc"
                    else:
                        bars = bars_5m
                        src = f"{v_name}_5m_bvc"
                    break
                if v_1m and not fallback_1m_bars:
                    fallback_1m_bars = v_1m
                    fallback_1m_venue = v_name

        # 2) 所有券商均无 5m 时，才用 Yahoo 5m 兜底（若券商拿到了 1m 则近端覆盖）
        if not bars:
            sub_5m = _fetch_yahoo_raw_bars(sym, "5m", "60d", http_get_json=http_get_json)
            bars_5m = _aggregate_bvc_subbars(sub_5m, interval, source="yahoo_5m_bvc") if sub_5m else []
            if fallback_1m_bars:
                bars_1m = _aggregate_bvc_subbars(fallback_1m_bars, interval, source=f"{fallback_1m_venue}_1m_bvc")
                merged = {int(b["t"]): b for b in bars_5m}
                for b in bars_1m:
                    merged[int(b["t"])] = b
                bars = [merged[k] for k in sorted(merged.keys())]
                src = f"{fallback_1m_venue}_1m_yahoo_5m_bvc" if bars_5m else f"{fallback_1m_venue}_1m_bvc"
            else:
                bars = bars_5m
                src = "yahoo_5m_bvc"
    elif interval == "1h":
        # 1) 全美股券商官方优先：优先 30m (270d) + 15m (60d) -> 100% 纯券商 1h BVC
        if allow_live_broker:
            for v_name, v_cli in venue_chain:
                v_30m = _try_fetch_tradfi_broker_bars(v_name, sym, frequency_minutes=30, days=270, broker_client=v_cli)
                v_15m = _try_fetch_tradfi_broker_bars(v_name, sym, frequency_minutes=15, days=60, broker_client=v_cli)
                if v_30m:
                    bars_30m = _aggregate_bvc_subbars(v_30m, "1h", source=f"{v_name}_30m_bvc")
                    if v_15m:
                        bars_15m = _aggregate_bvc_subbars(v_15m, "1h", source=f"{v_name}_15m_bvc")
                        merged = {int(b["t"]): b for b in bars_30m}
                        for b in bars_15m:
                            merged[int(b["t"])] = b
                        bars = [merged[k] for k in sorted(merged.keys())]
                        src = f"{v_name}_15m_30m_bvc"
                    else:
                        bars = bars_30m
                        src = f"{v_name}_30m_bvc"
                    break
                if v_15m:
                    bars = _aggregate_bvc_subbars(v_15m, "1h", source=f"{v_name}_15m_bvc")
                    src = f"{v_name}_15m_bvc"
                    break

        if not bars:
            raw_1h = _fetch_yahoo_raw_bars(sym, "60m", "730d", http_get_json=http_get_json)
            bars_1h = _aggregate_bvc_subbars(raw_1h, "1h", source="yahoo_1h_bvc") if raw_1h else []
            sub_15m = _fetch_yahoo_raw_bars(sym, "15m", "60d", http_get_json=http_get_json)
            if sub_15m:
                bars_sub = _aggregate_bvc_subbars(sub_15m, "1h", source="yahoo_15m_bvc")
                merged = {int(b["t"]): b for b in bars_1h}
                for b in bars_sub:
                    merged[int(b["t"])] = b
                bars = [merged[k] for k in sorted(merged.keys())]
                src = "yahoo_15m_1h_bvc"
            else:
                bars = bars_1h
                src = "yahoo_1h_bvc"
    elif interval == "4h":
        # 4h 盘中合成线：优先用券商 30m 盘中子柱聚合真实 4h，绝不落入日线分支冒充 4h
        if allow_live_broker:
            for v_name, v_cli in venue_chain:
                v_30m = _try_fetch_tradfi_broker_bars(v_name, sym, frequency_minutes=30, days=270, broker_client=v_cli)
                if v_30m:
                    bars = _aggregate_bvc_subbars(v_30m, "4h", source=f"{v_name}_30m_4h_bvc")
                    src = f"{v_name}_30m_4h_bvc"
                    break
        if not bars:
            raw_1h = _fetch_yahoo_raw_bars(sym, "60m", "730d", http_get_json=http_get_json)
            bars = _aggregate_bvc_subbars(raw_1h, "4h", source="yahoo_1h_4h_bvc") if raw_1h else []
            src = "yahoo_1h_4h_bvc"
    else:
        # 1d 日线：按活跃券商优先拉多年官方日线，最后 Yahoo 兜底
        if allow_live_broker:
            for v_name, v_cli in venue_chain:
                v_1d = _try_fetch_tradfi_broker_daily_bars(v_name, sym, days=3650, broker_client=v_cli)
                if v_1d:
                    bars = _aggregate_bvc_subbars(v_1d, "1d", source=f"{v_name}_1d_bvc")
                    src = f"{v_name}_1d_bvc"
                    break
        if not bars:
            raw_1d = _fetch_yahoo_raw_bars(sym, "1d", "10y", http_get_json=http_get_json)
            bars = _aggregate_bvc_subbars(raw_1d, "1d", source="yahoo_1d_bvc") if raw_1d else []
            src = "yahoo_1d_bvc"

    if not bars:
        return [], "unavailable"

    if vix_pts is None and tnx_pts is None:
        vix_pts, tnx_pts = _fetch_tradfi_macro_context(
            interval=interval,
            http_get_json=http_get_json,
            schwab_client=schwab_client,
        )
    bars = _enrich_tradfi_macro_fields(bars, vix_pts or [], tnx_pts or [], interval=interval)
    for b in bars:
        if not b.get("source"):
            b["source"] = src
    return bars[-target_bars:], src


def assess_data_richness(
    bars: Sequence[dict[str, Any]],
    *,
    interval: str = "15m",
    market: str | None = None,
) -> dict[str, Any]:
    """严格裸 K 门禁与样本深度评估（分别按 Crypto 交易所订单流与 TradFi 美股高频 BVC + VIX/美债利率评级）。"""
    n = len(bars)
    if n == 0:
        return {
            "level": "L0_EMPTY",
            "label_cn": "无数据",
            "is_naked_k": True,
            "sample_adequate": False,
            "bar_count": 0,
            "span_days": 0.0,
            "has_real_orderflow": False,
            "has_real_trades": False,
            "has_oi": False,
            "has_funding": False,
            "warning_cn": "本地研究仓尚无该标的数据，请点击「同步 3,000 根非裸K富数据」。",
        }

    src_sample = str(bars[-1].get("source") or "").lower()
    is_tradfi = (str(market).lower() in {"tradfi", "us_equity"}) if market else any(
        tag in src_sample for tag in ("yahoo", "schwab", "ibkr", "alpaca", "tradier")
    )

    t_first = int(bars[0].get("t") or 0)
    t_last = int(bars[-1].get("t") or 0)
    span_days = max(0.0, (t_last - t_first) / 86400.0) if t_last > t_first else (n * _INTERVAL_SEC.get(interval, 900) / 86400.0)

    tbv_cov = sum(1 for b in bars if float(b.get("tbv") or 0.0) > 0.0) / n
    trd_cov = sum(1 for b in bars if int(b.get("n") or b.get("trades") or 0) > 0) / n
    oi_cov = sum(1 for b in bars if float(b.get("oi") or 0.0) > 0.0) / n
    fr_cov = sum(1 for b in bars if abs(float(b.get("funding_rate") or 0.0)) > 1e-9) / n

    has_of = tbv_cov >= 0.70
    has_tr = trd_cov >= 0.70
    has_oi = oi_cov >= 0.10
    has_fr = fr_cov >= 0.10

    iv_low = str(interval or "15m").strip().lower()
    if is_tradfi:
        min_bars_req = {
            "5m": 1200,
            "15m": 1200,
            "1h": 900,
            "4h": 360,
            "1d": 250,
        }.get(iv_low, 900)
    else:
        min_bars_req = {
            "5m": 1500,
            "15m": 1500,
            "1h": 1500,
            "4h": 500,
            "1d": 300,
        }.get(iv_low, 500)
    sample_ok = n >= min_bars_req

    if has_of and has_tr and (has_oi or has_fr):
        level = "L3_FULL_MICROSTRUCTURE"
        label_cn = (
            "L3 · 美股富微结构（高频子柱 BVC + ^VIX/美债利率）"
            if is_tradfi
            else "L3 · 完整订单流 + 衍生品微结构"
        )
    elif has_of and has_tr:
        level = "L2_REAL_ORDERFLOW"
        label_cn = (
            "L2 · 美股高频子柱 BVC 订单流"
            if is_tradfi
            else "L2 · 真实主动买卖额 + 逐笔笔数"
        )
    else:
        level = "L1_NAKED_OHLCV"
        label_cn = "L1 · 裸 K（缺高频订单流与微结构）"

    warnings: list[str] = []
    if level == "L1_NAKED_OHLCV":
        if is_tradfi:
            warnings.append("当前美股仓仍为旧版裸 OHLCV 数据；请点击右侧一键同步「嘉信 1m / Yahoo 5m 高频 BVC 订单流 + ^VIX + ^TNX 美债利率」升级至 L3 美股富微结构。")
        else:
            warnings.append("当前仅含裸 OHLCV 数据（无真实主动买卖额/逐笔笔数/持仓量），严禁拿裸 K 跑微结构订单流策略；请同步完整订单流数据仓。")
    if not sample_ok:
        warnings.append(f"当前仅 {n} 根 K 线（跨度约 {span_days:.1f} 天），低于统计训练推荐深度 {min_bars_req} 根，树模型与 HMM 易过拟合；请先点「同步深度富数据」。")

    return {
        "level": level,
        "label_cn": label_cn,
        "is_naked_k": level == "L1_NAKED_OHLCV",
        "sample_adequate": sample_ok,
        "recommended_min_bars": min_bars_req,
        "bar_count": n,
        "span_days": round(span_days, 1),
        "has_real_orderflow": has_of,
        "has_real_trades": has_tr,
        "has_oi": has_oi,
        "has_funding": has_fr,
        "coverage": {
            "orderflow_pct": round(tbv_cov * 100.0, 1),
            "trades_pct": round(trd_cov * 100.0, 1),
            "oi_pct": round(oi_cov * 100.0, 1),
            "funding_pct": round(fr_cov * 100.0, 1),
        },
        "warning_cn": " ".join(warnings),
    }


_RICH_BARS_COLS = [
    "market", "symbol", "interval", "ts", "o", "h", "l", "c", "v", "qv",
    "trades", "tbv", "tbqv", "oi", "oi_usd", "funding_rate", "taker_ls_ratio", "source",
]


def _bulk_upsert_rich_rows(con: duckdb.DuckDBPyConnection, rows: list[tuple[Any, ...]]) -> None:
    """向量化单事务批量写入 rich_bars（比逐行 executemany 快 200~500 倍）。"""
    if not rows:
        return
    try:
        import pandas as pd

        df = pd.DataFrame(rows, columns=_RICH_BARS_COLS)
        con.register("_pq_rich_in", df)
        try:
            con.execute(
                """
                INSERT OR REPLACE INTO rich_bars (
                    market, symbol, interval, ts, o, h, l, c, v, qv, trades, tbv, tbqv, oi, oi_usd, funding_rate, taker_ls_ratio, source
                ) SELECT
                    market, symbol, interval, ts, o, h, l, c, v, qv, trades, tbv, tbqv, oi, oi_usd, funding_rate, taker_ls_ratio, source
                FROM _pq_rich_in
                """
            )
        finally:
            try:
                con.unregister("_pq_rich_in")
            except Exception:
                pass
        return
    except Exception:
        pass
    con.executemany(
        """
        INSERT OR REPLACE INTO rich_bars (
            market, symbol, interval, ts, o, h, l, c, v, qv, trades, tbv, tbqv, oi, oi_usd, funding_rate, taker_ls_ratio, source
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        rows,
    )


def upsert_rich_bars(
    market: str,
    symbol: str,
    interval: str,
    bars: Sequence[dict[str, Any]],
    *,
    db_path: Path = DEFAULT_WAREHOUSE_PATH,
    source: str = "",
) -> dict[str, Any]:
    """将富微观 K 线向量化单事务写入 DuckDB 仓并更新同步日志。"""
    if not bars:
        return {"ok": False, "inserted": 0}
    mkt = "tradfi" if str(market).lower() in {"tradfi", "us_equity"} else "crypto"
    sym = str(symbol).upper()
    iv = str(interval).lower()
    src = source or str(bars[-1].get("source") or "warehouse")
    preserve_bar_source = (not source) or any(
        tag in str(source) for tag in ("_1m_5m_", "_15m_30m_", "_1m_yahoo_5m_", "_15m_1h_")
    )

    rows = [
        (
            mkt,
            sym,
            iv,
            int(b["t"]),
            float(b["o"]),
            float(b["h"]),
            float(b["l"]),
            float(b["c"]),
            float(b.get("v") or 0.0),
            float(b.get("qv") or (float(b.get("v") or 0.0) * float(b["c"]))),
            int(b.get("n") or b.get("trades") or 0),
            float(b.get("tbv") or 0.0),
            float(b.get("tbqv") or 0.0),
            float(b.get("oi") or 0.0),
            float(b.get("oi_usd") or 0.0),
            float(b.get("funding_rate") or 0.0),
            float(b.get("taker_ls_ratio") or 1.0),
            str(b.get("source") or src) if preserve_bar_source else src,
        )
        for b in bars
    ]
    richness = assess_data_richness(bars, interval=iv, market=mkt)
    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")

    with warehouse_connection(db_path) as con:
        con.execute("BEGIN TRANSACTION")
        try:
            _bulk_upsert_rich_rows(con, rows)
            cnt_row = con.execute(
                "SELECT COUNT(*), MIN(ts), MAX(ts) FROM rich_bars WHERE market=? AND symbol=? AND interval=?",
                [mkt, sym, iv],
            ).fetchone()
            tot_cnt = int(cnt_row[0]) if cnt_row else len(rows)
            min_ts = int(cnt_row[1]) if cnt_row and cnt_row[1] is not None else int(bars[0]["t"])
            max_ts = int(cnt_row[2]) if cnt_row and cnt_row[2] is not None else int(bars[-1]["t"])
            con.execute(
                """
                INSERT OR REPLACE INTO warehouse_sync_log (
                    market, symbol, interval, bar_count, min_ts, max_ts, richness_level, source, synced_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [mkt, sym, iv, tot_cnt, min_ts, max_ts, richness["level"], src, now_iso],
            )
            con.execute("COMMIT")
        except Exception:
            try:
                con.execute("ROLLBACK")
            except Exception:
                pass
            raise
    _invalidate_research_caches(Path(db_path))
    return {"ok": True, "symbol": sym, "inserted": len(rows), "total_bars": tot_cnt, "richness": richness}


def _rich_rows_to_bars(rows) -> list[dict[str, Any]]:
    """把 DuckDB rich_bars 查询结果行转换为标准 OHLCV bar dict 列表（单标的/批量共用）。"""
    out: list[dict[str, Any]] = []
    for r in rows:
        out.append({
            "t": int(r[0]),
            "o": float(r[1]),
            "h": float(r[2]),
            "l": float(r[3]),
            "c": float(r[4]),
            "v": float(r[5]),
            "qv": float(r[6]),
            "n": int(r[7]),
            "tbv": float(r[8]),
            "tbqv": float(r[9]),
            "oi": float(r[10]),
            "oi_usd": float(r[11]),
            "funding_rate": float(r[12]),
            "taker_ls_ratio": float(r[13]),
            "source": str(r[14] or ""),
        })
    return out


def get_symbol_date_range(
    market: str,
    symbol: str,
    interval: str = "15m",
    *,
    db_path: Path = DEFAULT_WAREHOUSE_PATH,
) -> dict[str, Any]:
    """毫秒级查询本地 DuckDB 数据仓中指定标的的可用起止时间戳与日期边界。"""
    if not db_path.is_file():
        return {"available": False, "min_ts": None, "max_ts": None, "min_date": "", "max_date": "", "total_bars": 0}
    mkt = "tradfi" if str(market).lower() in {"tradfi", "us_equity", "tradfi_50"} else "crypto"
    sym = str(symbol).upper()
    iv = str(interval).lower()
    with warehouse_connection(db_path) as con:
        row = con.execute(
            """
            SELECT MIN(ts), MAX(ts), COUNT(*)
            FROM rich_bars
            WHERE market=? AND symbol=? AND interval=?
            """,
            [mkt, sym, iv],
        ).fetchone()
    if not row or not row[2] or row[0] is None or row[1] is None:
        return {"available": False, "min_ts": None, "max_ts": None, "min_date": "", "max_date": "", "total_bars": 0}
    min_ts = int(row[0])
    max_ts = int(row[1])
    min_dt = datetime.fromtimestamp(min_ts, tz=timezone.utc).strftime("%Y-%m-%d")
    max_dt = datetime.fromtimestamp(max_ts, tz=timezone.utc).strftime("%Y-%m-%d")
    return {
        "available": True,
        "min_ts": min_ts,
        "max_ts": max_ts,
        "min_date": min_dt,
        "max_date": max_dt,
        "total_bars": int(row[2]),
    }


def load_rich_bars_from_warehouse(
    market: str,
    symbol: str,
    interval: str = "15m",
    *,
    limit: int = 3000,
    start_ts: int | None = None,
    end_ts: int | None = None,
    db_path: Path = DEFAULT_WAREHOUSE_PATH,
) -> list[dict[str, Any]]:
    if not db_path.is_file():
        return []
    mkt = "tradfi" if str(market).lower() in {"tradfi", "us_equity", "tradfi_50"} else "crypto"
    sym = str(symbol).upper()
    iv = str(interval).lower()
    clauses = ["market=?", "symbol=?", "interval=?"]
    params: list[Any] = [mkt, sym, iv]
    if start_ts is not None:
        clauses.append("ts>=?")
        params.append(int(start_ts))
    if end_ts is not None:
        clauses.append("ts<=?")
        params.append(int(end_ts))
    where_sql = " AND ".join(clauses)
    lim = max(50, min(25000, int(limit)))
    params.append(lim)
    with warehouse_connection(db_path) as con:
        rows = con.execute(
            f"""
            SELECT ts, o, h, l, c, v, qv, trades, tbv, tbqv, oi, oi_usd, funding_rate, taker_ls_ratio, source
            FROM (
                SELECT * FROM rich_bars
                WHERE {where_sql}
                ORDER BY ts DESC
                LIMIT ?
            ) sub
            ORDER BY ts ASC
            """,
            params,
        ).fetchall()

    return _rich_rows_to_bars(rows)




def load_rich_bars_many(
    market: str,
    symbols: Sequence[str],
    interval: str = "15m",
    *,
    limit: int = 3000,
    db_path: Path = DEFAULT_WAREHOUSE_PATH,
) -> dict[str, list[dict[str, Any]]]:
    """一次连接批量读取多标的富数据（等价于逐标的 load_rich_bars_from_warehouse，省掉重复开库与文件锁开销）。"""
    sym_list = [str(s).strip().upper() for s in symbols if str(s).strip()]
    if not sym_list:
        return {}
    if not db_path.is_file():
        return {sym: [] for sym in sym_list}
    mkt = "tradfi" if str(market).lower() in {"tradfi", "us_equity"} else "crypto"
    iv = str(interval).lower()
    lim = max(50, int(limit))
    sql = """
        SELECT ts, o, h, l, c, v, qv, trades, tbv, tbqv, oi, oi_usd, funding_rate, taker_ls_ratio, source
        FROM (
            SELECT * FROM rich_bars
            WHERE market=? AND symbol=? AND interval=?
            ORDER BY ts DESC
            LIMIT ?
        ) sub
        ORDER BY ts ASC
        """
    out: dict[str, list[dict[str, Any]]] = {}
    with warehouse_connection(db_path) as con:
        for sym in sym_list:
            rows = con.execute(sql, [mkt, sym, iv, lim]).fetchall()
            out[sym] = _rich_rows_to_bars(rows)
    return out


def get_warehouse_status(
    *,
    market: str | None = None,
    interval: str | None = None,
    db_path: Path = DEFAULT_WAREHOUSE_PATH,
) -> dict[str, Any]:
    """查询本地 DuckDB 研究数据仓覆盖情况（每标的深度、跨度天数、L1/L2/L3 级别）。"""
    if not db_path.is_file():
        return {
            "ok": True,
            "db_path": str(db_path),
            "db_size_mb": 0.0,
            "total_rows": 0,
            "symbol_count": 0,
            "datasets": [],
        }

    with warehouse_connection(db_path) as con:
        total_rows = int(con.execute("SELECT COUNT(*) FROM rich_bars").fetchone()[0])
        where = []
        params: list[Any] = []
        if market:
            where.append("market = ?")
            params.append("tradfi" if str(market).lower() in {"tradfi", "us_equity"} else "crypto")
        if interval:
            where.append("interval = ?")
            params.append(str(interval).lower())
        sql = "SELECT market, symbol, interval, bar_count, min_ts, max_ts, richness_level, source, synced_utc FROM warehouse_sync_log"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY market, interval, bar_count DESC, symbol"
        rows = con.execute(sql, params).fetchall()

    datasets = []
    for r in rows:
        span_days = max(0.0, (int(r[5]) - int(r[4])) / 86400.0) if int(r[5]) > int(r[4]) else 0.0
        datasets.append({
            "market": r[0],
            "symbol": r[1],
            "interval": r[2],
            "bar_count": int(r[3]),
            "min_ts": int(r[4]),
            "max_ts": int(r[5]),
            "span_days": round(span_days, 1),
            "richness_level": r[6],
            "source": r[7],
            "synced_utc": r[8],
        })

    size_mb = round(db_path.stat().st_size / (1024 * 1024), 2)
    return {
        "ok": True,
        "db_path": str(db_path),
        "db_size_mb": size_mb,
        "total_rows": total_rows,
        "symbol_count": len({(d["market"], d["symbol"]) for d in datasets}),
        "datasets": datasets,
    }


def sync_rich_universe_to_warehouse(
    *,
    market: str = "crypto",
    symbols: Sequence[str] | None = None,
    interval: str = "15m",
    target_bars: int = 3000,
    include_derivatives: bool = True,
    preferred_venue: str | None = None,
    db_path: Path = DEFAULT_WAREHOUSE_PATH,
    http_get_json: Callable[[str, float], Any] | None = None,
) -> dict[str, Any]:
    """并发分页拉取多标的深度富数据集（按当前活跃交易平台/券商官方接口优先）并写入本机 DuckDB 仓。"""
    raw_mkt = str(market or "crypto").strip().lower()
    is_broad50 = raw_mkt in {"tradfi_50", "us_equity_50", "broad_50"}
    is_crypto_broad = raw_mkt in {"crypto_broad", "crypto_36", "crypto_50"}
    mkt = "tradfi" if (is_broad50 or raw_mkt in {"tradfi", "us_equity"}) else "crypto"
    iv = str(interval or ("15m" if mkt == "crypto" else "1d")).lower()
    default_pool = (
        (CRYPTO_BROAD_36_UNIVERSE if is_crypto_broad else CRYPTO_RICH_UNIVERSE)
        if mkt == "crypto"
        else (TRADFI_BROAD_50_UNIVERSE if is_broad50 else TRADFI_RICH_UNIVERSE)
    )
    sym_list = [str(s).strip().upper() for s in (symbols or default_pool) if str(s).strip()]
    lim = max(500, min(10000, int(target_bars)))

    active_crypto_venue = _resolve_active_crypto_venue(preferred_venue) if mkt == "crypto" else ""
    active_tradfi_venue = _resolve_active_tradfi_venue(preferred_venue) if mkt == "tradfi" else ""
    fapi_ok = _probe_binance_fapi_reachable(http_get_json) if mkt == "crypto" else False
    tradfi_vix: list[tuple[int, float]] = []
    tradfi_tnx: list[tuple[int, float]] = []
    if mkt == "tradfi" and include_derivatives:
        tradfi_vix, tradfi_tnx = _fetch_tradfi_macro_context(interval=iv, http_get_json=http_get_json)

    schwab_core_set = set(TRADFI_RICH_UNIVERSE[:12]) if is_broad50 else set(sym_list)

    def _fetch_one(sym: str) -> tuple[str, list[dict[str, Any]], str]:
        if mkt == "crypto":
            bars, src = _fetch_crypto_platform_rich_klines(
                sym,
                interval=iv,
                target_bars=lim,
                preferred_venue=active_crypto_venue,
                http_get_json=http_get_json,
                prefer_fapi=fapi_ok,
            )
            if bars and include_derivatives:
                bars = _enrich_crypto_derivatives_fields(
                    sym,
                    iv,
                    bars,
                    preferred_venue=active_crypto_venue,
                    http_get_json=http_get_json,
                    prefer_fapi=fapi_ok,
                )
        else:
            bars, src = _fetch_tradfi_deep_bars(
                sym,
                interval=iv,
                target_bars=lim,
                vix_pts=tradfi_vix,
                tnx_pts=tradfi_tnx,
                use_schwab_1m=(sym in schwab_core_set),
                preferred_venue=active_tradfi_venue,
                http_get_json=http_get_json,
            )
        return sym, bars, src

    # 1) 多线程纯并发拉取行情（不碰 DuckDB，彻底避免 Windows 多线程文件锁冲突）
    fetched_list: list[tuple[str, list[dict[str, Any]], str]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(6 if (is_broad50 or is_crypto_broad) else 4, max(1, len(sym_list)))) as pool:
        futs = [pool.submit(_fetch_one, s) for s in sym_list]
        for f in futs:
            try:
                fetched_list.append(f.result())
            except Exception as err:
                fetched_list.append(("", [], str(err)))

    # 2) 主线程持锁单连接 + 单事务向量化批量写入全部标的（36,000 行 < 0.2s，彻底杜绝文件锁占用）
    results: list[dict[str, Any]] = []
    all_rows: list[tuple[Any, ...]] = []
    valid_meta: list[tuple[str, str, dict[str, Any], int, int]] = []
    for sym, bars, src in fetched_list:
        if not sym:
            continue
        if not bars:
            results.append({"symbol": sym, "ok": False, "error": "行情源暂不可达或返回为空"})
            continue
        rich = assess_data_richness(bars, interval=iv, market=mkt)
        eff_src = src or str(bars[-1].get("source") or "warehouse")
        preserve_bar_src = any(tag in str(eff_src) for tag in ("_1m_5m_", "_15m_30m_", "_1m_yahoo_5m_", "_15m_1h_"))
        valid_meta.append((sym, eff_src, rich, int(bars[0]["t"]), int(bars[-1]["t"])))
        for b in bars:
            all_rows.append((
                mkt, sym, iv, int(b["t"]), float(b["o"]), float(b["h"]), float(b["l"]), float(b["c"]),
                float(b.get("v") or 0.0),
                float(b.get("qv") or (float(b.get("v") or 0.0) * float(b["c"]))),
                int(b.get("n") or b.get("trades") or 0),
                float(b.get("tbv") or 0.0),
                float(b.get("tbqv") or 0.0),
                float(b.get("oi") or 0.0),
                float(b.get("oi_usd") or 0.0),
                float(b.get("funding_rate") or 0.0),
                float(b.get("taker_ls_ratio") or 1.0),
                str(b.get("source") or eff_src) if preserve_bar_src else eff_src,
            ))

    if all_rows:
        now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with warehouse_connection(db_path) as con:
            con.execute("BEGIN TRANSACTION")
            try:
                # 拿到纯官方券商/平台数据时，清理同标的旧回退镜像/yahoo 残留避免混源污染
                if mkt == "tradfi":
                    for sym, eff_src, _rich, _min_t, _max_t in valid_meta:
                        if eff_src.startswith(("schwab_", "alpaca_", "tradier_", "ibkr_")) and "yahoo" not in eff_src:
                            con.execute(
                                "DELETE FROM rich_bars WHERE market=? AND symbol=? AND interval=? AND source LIKE 'yahoo_%'",
                                [mkt, sym, iv],
                            )
                elif mkt == "crypto":
                    for sym, eff_src, _rich, _min_t, _max_t in valid_meta:
                        if eff_src in {"binance_fapi_rich", "bybit_v5_rich", "okx_v5_rich"} or eff_src.endswith("_perp_rich"):
                            con.execute(
                                "DELETE FROM rich_bars WHERE market=? AND symbol=? AND interval=? AND source = 'binance_vision_rich'",
                                [mkt, sym, iv],
                            )
                _bulk_upsert_rich_rows(con, all_rows)
                for sym, eff_src, rich, min_t_fb, max_t_fb in valid_meta:
                    cnt_row = con.execute(
                        "SELECT COUNT(*), MIN(ts), MAX(ts) FROM rich_bars WHERE market=? AND symbol=? AND interval=?",
                        [mkt, sym, iv],
                    ).fetchone()
                    tot_cnt = int(cnt_row[0]) if cnt_row else rich["bar_count"]
                    min_ts = int(cnt_row[1]) if cnt_row and cnt_row[1] is not None else min_t_fb
                    max_ts = int(cnt_row[2]) if cnt_row and cnt_row[2] is not None else max_t_fb
                    con.execute(
                        """
                        INSERT OR REPLACE INTO warehouse_sync_log (
                            market, symbol, interval, bar_count, min_ts, max_ts, richness_level, source, synced_utc
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        [mkt, sym, iv, tot_cnt, min_ts, max_ts, rich["level"], eff_src, now_iso],
                    )
                    results.append({
                        "symbol": sym,
                        "ok": True,
                        "source": eff_src,
                        "bars": tot_cnt,
                        "richness_level": rich["level"],
                        "span_days": rich["span_days"],
                    })
                con.execute("COMMIT")
            except Exception:
                try:
                    con.execute("ROLLBACK")
                except Exception:
                    pass
                raise
        _invalidate_research_caches(Path(db_path))

    ok_cnt = sum(1 for r in results if r.get("ok"))
    status = get_warehouse_status(db_path=db_path)
    return {
        "ok": ok_cnt > 0,
        "market": mkt,
        "interval": iv,
        "target_bars": lim,
        "synced_count": ok_cnt,
        "requested_count": len(sym_list),
        "fapi_derivatives_available": fapi_ok,
        "results": results,
        "warehouse": status,
    }


def generate_correlated_universe_benchmark(
    symbols: Sequence[str],
    *,
    interval: str = "15m",
    count: int = 2000,
) -> dict[str, list[dict[str, Any]]]:
    """生成带共同市场因子 + 真实截面动量持续性 + 真实订单流/OI/资金费率结构的确定性多标的离线基准集（仅在无网/测试下显式使用）。"""
    n_bars = max(200, int(count))
    step = _INTERVAL_SEC.get(interval, 900)
    now_ts = int(datetime.now(timezone.utc).timestamp())
    start_ts = (now_ts // step) * step - n_bars * step

    # 共同市场因子（含 4 段明显体制：牛市 -> 震荡 -> 高波回撤 -> 复苏）
    rng_mkt = np.random.default_rng(20260402)
    seg = max(40, n_bars // 4)
    mkt_ret = np.zeros(n_bars, dtype=np.float64)
    for i in range(n_bars):
        b = min(3, i // seg)
        if b == 0:
            mkt_ret[i] = 0.00035 + rng_mkt.normal(0.0, 0.0028)
        elif b == 1:
            mkt_ret[i] = 0.00002 + rng_mkt.normal(0.0, 0.0020)
        elif b == 2:
            mkt_ret[i] = -0.00055 + rng_mkt.normal(0.0, 0.0075)
        else:
            mkt_ret[i] = 0.00032 + rng_mkt.normal(0.0, 0.0034)

    panel: dict[str, list[dict[str, Any]]] = {}
    for s_idx, sym in enumerate(symbols):
        seed = int(hashlib.sha256(f"{sym}|{interval}|pq-cs-v2".encode("utf-8")).hexdigest()[:8], 16)
        rng = np.random.default_rng(seed)
        beta = 0.75 + 0.55 * ((s_idx % 5) / 4.0)
        base_px = 68000.0 if "BTC" in sym else (3300.0 if "ETH" in sym else (150.0 + s_idx * 18.0))
        px = base_px
        alpha_state = float(rng.normal(0.0, 0.4))
        oi_val = 25000.0 * (1.0 + 0.2 * (s_idx % 4))
        bars: list[dict[str, Any]] = []
        for i in range(n_bars):
            # AR(1) 持续性 Alpha（形成温和但可统计检验的截面与时序动量 + 订单流领先特征）
            alpha_state = 0.92 * alpha_state + float(rng.normal(0.0, 0.22))
            idio = 0.00045 * np.tanh(alpha_state) + float(rng.normal(0.0, 0.0032))
            ret = beta * mkt_ret[i] + idio
            o = px
            c = max(1e-4, o * math.exp(ret))
            wick = abs(float(rng.normal(0.0, 0.0022))) * max(o, c)
            h = max(o, c) + wick
            l = max(1e-4, min(o, c) - wick)
            v = max(5.0, (180.0 + s_idx * 15.0) * math.exp(float(rng.normal(0.0, 0.35)) + 0.25 * abs(alpha_state)))
            qv = v * c
            buy_frac = float(np.clip(0.5 + 0.24 * np.tanh(alpha_state + ret * 80.0), 0.14, 0.86))
            tbv = v * buy_frac
            tbqv = qv * buy_frac
            oi_val = max(1000.0, oi_val * (1.0 + 0.004 * np.tanh(alpha_state) + float(rng.normal(0.0, 0.003))))
            fr = float(np.clip(0.0001 + 0.00018 * np.tanh(alpha_state), -0.001, 0.0015))
            bars.append({
                "t": start_ts + i * step,
                "o": round(o, 4),
                "h": round(h, 4),
                "l": round(l, 4),
                "c": round(c, 4),
                "v": round(v, 3),
                "qv": round(qv, 2),
                "n": int(max(20, round(v * 3.1))),
                "tbv": round(tbv, 3),
                "tbqv": round(tbqv, 2),
                "oi": round(oi_val, 2),
                "oi_usd": round(oi_val * c, 2),
                "funding_rate": round(fr, 6),
                "taker_ls_ratio": round(buy_frac / max(1.0 - buy_frac, 0.05), 3),
                "source": "offline_deterministic_benchmark",
            })
            px = c
        panel[sym] = bars
    return panel


def split_in_out_sample(bars: Sequence[dict[str, Any]], *, oos_ratio: float = 0.20) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """严格按时间切分前 (1 - oos_ratio) 研发训练区与后 oos_ratio 硬锁样本外盲测区（OOS）。"""
    n = len(bars)
    r = max(0.10, min(0.35, float(oos_ratio)))
    split_idx = int(n * (1.0 - r))
    return list(bars[:split_idx]), list(bars[split_idx:])


_SPLIT_RATIOS: tuple[float, ...] = (
    0.05, 0.1, 0.125, 0.2, 0.25, 1.0 / 3.0, 0.5, 2.0, 3.0, 4.0, 5.0, 8.0, 10.0, 20.0,
)


def audit_panel_data_integrity(
    panel: Mapping[str, Sequence[dict[str, Any]]],
    *,
    market: str = "crypto",
    interval: str = "1h",
    oos_ratio: float = 0.20,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """扫描多标的面板的未复权拆并股嫌疑、事件/财报爆量跳空与 80%/20% IS/OOS 源拼接漂移。"""
    mkt = "tradfi" if str(market or "crypto").lower().startswith(("tradfi", "us", "stock", "equity")) else "crypto"
    all_sources: set[str] = set()
    mixed_syms: list[dict[str, Any]] = []
    split_suspects: list[dict[str, Any]] = []
    event_gaps: list[dict[str, Any]] = []
    is_oi_covs: list[float] = []
    oos_oi_covs: list[float] = []
    smd_vals: list[float] = []
    r_oos = max(0.10, min(0.35, float(oos_ratio)))

    for sym, bars in (panel or {}).items():
        if not bars or len(bars) < 20:
            continue
        sym_u = str(sym).upper()
        sym_srcs = {str(b.get("source") or "").strip() for b in bars if str(b.get("source") or "").strip()}
        all_sources.update(sym_srcs)
        if len(sym_srcs) > 1:
            mixed_syms.append({"symbol": sym_u, "sources": sorted(sym_srcs)})

        split_idx = max(1, min(len(bars) - 1, int(len(bars) * (1.0 - r_oos))))
        oi_flags = [1.0 if float(b.get("oi") or 0.0) > 1e-9 else 0.0 for b in bars]
        is_oi_covs.append(float(np.mean(oi_flags[:split_idx])) * 100.0)
        oos_oi_covs.append(float(np.mean(oi_flags[split_idx:])) * 100.0)

        buy_ratios = [
            float(b.get("tbv") or 0.0) / float(b.get("v"))
            for b in bars
            if float(b.get("v") or 0.0) > 1e-9
        ]
        if len(buy_ratios) >= 40:
            b_sp = max(10, int(len(buy_ratios) * (1.0 - r_oos)))
            is_seg = np.array(buy_ratios[:b_sp], dtype=np.float64)
            oos_seg = np.array(buy_ratios[b_sp:], dtype=np.float64)
            pooled_sd = math.sqrt(max(1e-9, 0.5 * (float(np.var(is_seg)) + float(np.var(oos_seg)))))
            smd_vals.append(abs(float(np.mean(oos_seg)) - float(np.mean(is_seg))) / pooled_sd)

        vols = [float(b.get("v") or 0.0) for b in bars]
        for i in range(1, len(bars)):
            prev_c = float(bars[i - 1].get("c") or 0.0)
            cur_o = float(bars[i].get("o") or 0.0)
            if prev_c <= 1e-12 or cur_o <= 1e-12:
                continue
            r_open = cur_o / prev_c
            if abs(r_open - 1.0) < 0.25:
                continue
            base_vols = [v for v in vols[max(0, i - 20) : i] if v > 0.0]
            avg_v = float(np.mean(base_vols)) if base_vols else 0.0
            vol_mult = (vols[i] / avg_v) if avg_v > 1e-9 else 1.0
            rel_err = min(abs(r_open - sr) / sr for sr in _SPLIT_RATIOS)
            rec = {
                "symbol": sym_u,
                "ts": int(bars[i].get("t") or 0),
                "prev_close": round(prev_c, 6),
                "open_price": round(cur_o, 6),
                "jump_pct": round((r_open - 1.0) * 100.0, 2),
                "open_ratio": round(r_open, 4),
                "nearest_split_rel_err": round(rel_err, 4),
                "volume_ratio": round(vol_mult, 2),
                "source": str(bars[i].get("source") or ""),
            }
            if rel_err <= 0.035 and abs(r_open - 1.0) >= 0.45 and vol_mult < 2.2:
                rec["action_type"] = "UNADJUSTED_SPLIT_SUSPECT"
                split_suspects.append(rec)
            else:
                rec["action_type"] = "EARNINGS_OR_EVENT_GAP"
                event_gaps.append(rec)

    if split_suspects and db_path is not None and db_path.is_file():
        now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
        try:
            with warehouse_connection(db_path) as con:
                for sp in split_suspects:
                    con.execute(
                        """
                        INSERT OR REPLACE INTO corporate_actions (
                            market, symbol, effective_ts, action_type, split_ratio,
                            prev_close, open_price, volume_ratio, auto_detected, note, detected_utc
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        [
                            mkt, sp["symbol"], sp["ts"], "UNADJUSTED_SPLIT_SUSPECT",
                            sp["open_ratio"], sp["prev_close"], sp["open_price"],
                            sp["volume_ratio"], True, f"auto_audit:{interval}", now_iso,
                        ],
                    )
        except Exception:
            pass

    is_oi_cov = float(np.mean(is_oi_covs)) if is_oi_covs else 0.0
    oos_oi_cov = float(np.mean(oos_oi_covs)) if oos_oi_covs else 0.0
    max_smd = float(max(smd_vals)) if smd_vals else 0.0
    return {
        "ok": True,
        "market": mkt,
        "interval": interval,
        "distinct_sources": sorted(all_sources),
        "mixed_source_symbols": mixed_syms,
        "unadjusted_split_suspects": split_suspects,
        "event_or_earnings_gaps": event_gaps[:12],
        "is_oi_coverage_pct": round(is_oi_cov, 1),
        "oos_oi_coverage_pct": round(oos_oi_cov, 1),
        "orderflow_is_oos_smd": round(max_smd, 3),
        "oi_covariate_shift_detected": abs(oos_oi_cov - is_oi_cov) >= 35.0,
        "orderflow_stitch_drift_detected": max_smd >= 0.65,
    }


def maintain_warehouse(
    *,
    db_path: Path = DEFAULT_WAREHOUSE_PATH,
    max_agg_age_days: int = 7,
) -> dict[str, Any]:
    """长期 7×24 挂机自愈维护：净化混源残留、清理过期逐笔 agg_trades 缓存并执行 DuckDB CHECKPOINT 压缩空间。"""
    if not db_path.is_file():
        return {"ok": True, "skipped": True, "reason": "warehouse_not_initialized", "size_before_mb": 0.0, "size_after_mb": 0.0, "purged_mixed_source_bars": 0}

    size_before = round(db_path.stat().st_size / (1024 * 1024), 2)
    cutoff_ms = int((time.time() - max(1, int(max_agg_age_days)) * 86400.0) * 1000.0)
    deleted_ticks = 0
    purged_mixed = 0

    with warehouse_connection(db_path) as con:
        try:
            c_before = int(con.execute("SELECT COUNT(*) FROM rich_bars").fetchone()[0])
            con.execute(
                """
                DELETE FROM rich_bars
                WHERE market = 'crypto' AND source = 'binance_vision_rich'
                  AND EXISTS (
                      SELECT 1 FROM rich_bars r2
                      WHERE r2.market = 'crypto'
                        AND r2.symbol = rich_bars.symbol
                        AND r2.interval = rich_bars.interval
                        AND (r2.source IN ('binance_fapi_rich', 'bybit_v5_rich', 'okx_v5_rich') OR r2.source LIKE '%_perp_rich')
                  )
                """
            )
            con.execute(
                """
                DELETE FROM rich_bars
                WHERE market = 'tradfi' AND source LIKE 'yahoo_%'
                  AND EXISTS (
                      SELECT 1 FROM rich_bars r2
                      WHERE r2.market = 'tradfi'
                        AND r2.symbol = rich_bars.symbol
                        AND r2.interval = rich_bars.interval
                        AND (r2.source LIKE 'schwab_%' OR r2.source LIKE 'ibkr_%' OR r2.source LIKE 'alpaca_%' OR r2.source LIKE 'tradier_%')
                        AND r2.source NOT LIKE '%yahoo%'
                  )
                """
            )
            # 清除历史误把日线贴上 tradfi 4h 标签的冒充行及其同步日志
            con.execute(
                """
                DELETE FROM rich_bars
                WHERE market = 'tradfi' AND interval = '4h' AND source LIKE '%_1d_bvc'
                """
            )
            con.execute(
                """
                DELETE FROM warehouse_sync_log
                WHERE market = 'tradfi' AND interval = '4h' AND source LIKE '%_1d_bvc'
                """
            )
            c_after = int(con.execute("SELECT COUNT(*) FROM rich_bars").fetchone()[0])
            purged_mixed = max(0, c_before - c_after)
        except Exception:
            purged_mixed = 0
        try:
            has_agg = con.execute(
                "SELECT COUNT(*) FROM information_schema.tables WHERE table_name = 'agg_trades'"
            ).fetchone()[0]
            if has_agg:
                cnt_before = int(con.execute("SELECT COUNT(*) FROM agg_trades").fetchone()[0])
                con.execute("DELETE FROM agg_trades WHERE ts_ms < ?", [cutoff_ms])
                cnt_after = int(con.execute("SELECT COUNT(*) FROM agg_trades").fetchone()[0])
                deleted_ticks = max(0, cnt_before - cnt_after)
        except Exception:
            pass
        try:
            con.execute("CHECKPOINT")
        except Exception:
            pass
        total_bars = int(con.execute("SELECT COUNT(*) FROM rich_bars").fetchone()[0])

    _invalidate_research_caches(Path(db_path))
    size_after = round(db_path.stat().st_size / (1024 * 1024), 2)
    return {
        "ok": True,
        "db_path": str(db_path),
        "total_bars": total_bars,
        "purged_mixed_source_bars": purged_mixed,
        "deleted_expired_ticks": deleted_ticks,
        "size_before_mb": size_before,
        "size_after_mb": size_after,
        "maintained_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


def _opt_finite_float(val: Any) -> float | None:
    if val is None:
        return None
    try:
        x = float(val)
        return x if math.isfinite(x) else None
    except (TypeError, ValueError):
        return None


def upsert_options_surface_snapshot(
    records: Mapping[str, Any] | Sequence[Mapping[str, Any]],
    *,
    as_of_date: str | None = None,
    db_path: Path = DEFAULT_WAREHOUSE_PATH,
) -> int:
    """幂等写入每日 OPRA 期权曲面与做市商 GEX 快照至 DuckDB options_surface_snapshots 表。"""
    if isinstance(records, Mapping):
        rec_list: list[Mapping[str, Any]] = [records]
    else:
        rec_list = [r for r in records if isinstance(r, Mapping)]
    if not rec_list:
        return 0

    default_day = str(as_of_date or datetime.now(timezone.utc).strftime("%Y-%m-%d")).strip()
    rows: list[tuple[Any, ...]] = []
    for rec in rec_list:
        sym = str(rec.get("symbol") or "").strip().upper()
        if not sym:
            continue
        captured = str(rec.get("captured_utc") or datetime.now(timezone.utc).isoformat(timespec="seconds"))
        day_val = str(rec.get("as_of_date") or default_day or captured[:10]).strip()[:10]
        rnd = rec.get("rnd") if isinstance(rec.get("rnd"), Mapping) else {}
        spot = _opt_finite_float(rec.get("spot"))
        if spot is None:
            spot = _opt_finite_float(rec.get("underlying_price"))
        left_tail = _opt_finite_float(rec.get("left_tail_prob"))
        if left_tail is None:
            left_tail = _opt_finite_float(rnd.get("left_tail_prob"))
        if left_tail is None:
            left_tail = _opt_finite_float(rnd.get("crash_prob_10pct"))
        rows.append(
            (
                day_val,
                sym,
                captured,
                float(spot or 0.0),
                _opt_finite_float(rec.get("iv_30d")),
                _opt_finite_float(rec.get("iv_90d")),
                _opt_finite_float(rec.get("term_ratio_30_90")),
                _opt_finite_float(rec.get("skew_25d")),
                _opt_finite_float(rec.get("put_call_vol_ratio")),
                _opt_finite_float(rec.get("put_call_oi_ratio")),
                float(_opt_finite_float(rec.get("total_net_gex_m")) or 0.0),
                _opt_finite_float(rec.get("zero_gamma_flip")),
                str(rec.get("gamma_regime") or "TRANSITION_ZONE"),
                float(left_tail or 0.0),
                int(rec.get("n_contracts") or 0),
                str(rec.get("data_source") or "schwab_opra_live"),
            )
        )
    if not rows:
        return 0

    with warehouse_connection(db_path) as con:
        con.executemany(
            """
            INSERT OR REPLACE INTO options_surface_snapshots (
                as_of_date, symbol, captured_utc, spot,
                iv_30d, iv_90d, term_ratio_30_90, skew_25d,
                put_call_vol_ratio, put_call_oi_ratio,
                total_net_gex_m, zero_gamma_flip, gamma_regime,
                left_tail_prob, n_contracts, data_source
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )
    _invalidate_research_caches(Path(db_path))
    return len(rows)


def query_options_surface_history(
    symbol: str,
    *,
    start_date: str | None = None,
    end_date: str | None = None,
    limit: int = 365,
    db_path: Path = DEFAULT_WAREHOUSE_PATH,
) -> list[dict[str, Any]]:
    """按 PIT 升序查询本地已沉淀的期权曲面与做市商 GEX 历史快照。"""
    sym = str(symbol or "").strip().upper()
    if not sym or not Path(db_path).is_file():
        return []
    clauses = ["symbol = ?"]
    params: list[Any] = [sym]
    if start_date:
        clauses.append("as_of_date >= ?")
        params.append(str(start_date).strip()[:10])
    if end_date:
        clauses.append("as_of_date <= ?")
        params.append(str(end_date).strip()[:10])
    lim = max(1, min(5000, int(limit)))
    sql = (
        "SELECT as_of_date, symbol, captured_utc, spot, iv_30d, iv_90d, "
        "term_ratio_30_90, skew_25d, put_call_vol_ratio, put_call_oi_ratio, "
        "total_net_gex_m, zero_gamma_flip, gamma_regime, left_tail_prob, "
        "n_contracts, data_source "
        f"FROM options_surface_snapshots WHERE {' AND '.join(clauses)} "
        f"ORDER BY as_of_date ASC LIMIT {lim}"
    )
    cols = (
        "as_of_date",
        "symbol",
        "captured_utc",
        "spot",
        "iv_30d",
        "iv_90d",
        "term_ratio_30_90",
        "skew_25d",
        "put_call_vol_ratio",
        "put_call_oi_ratio",
        "total_net_gex_m",
        "zero_gamma_flip",
        "gamma_regime",
        "left_tail_prob",
        "n_contracts",
        "data_source",
    )
    with warehouse_connection(db_path) as con:
        fetched = con.execute(sql, params).fetchall()
    return [dict(zip(cols, row)) for row in fetched]


def _normalize_iso_date(raw: Any) -> str | None:
    """严格规范化为 YYYY-MM-DD 日期字符串；非法输入返回 None。"""
    if raw is None:
        return None
    txt = str(raw).strip()
    if len(txt) < 10:
        return None
    head = txt[:10]
    try:
        return date.fromisoformat(head).isoformat()
    except ValueError:
        return None


def _iso_date_to_utc_ts(iso_day: str) -> int:
    """将 YYYY-MM-DD 转为当日 00:00:00 UTC 秒级整数时间戳。"""
    d = date.fromisoformat(iso_day)
    return int(datetime(d.year, d.month, d.day, tzinfo=timezone.utc).timestamp())


def _normalize_filter_tokens(values: str | Sequence[str] | None) -> list[str] | None:
    if values is None:
        return None
    if isinstance(values, str):
        tok = values.strip().upper()
        return [tok] if tok else []
    seen: set[str] = set()
    out: list[str] = []
    for v in values:
        tok = str(v or "").strip().upper()
        if tok and tok not in seen:
            seen.add(tok)
            out.append(tok)
    return out


def upsert_macro_pit_series(
    records: Mapping[str, Any] | Sequence[Mapping[str, Any]],
    *,
    db_path: Path = DEFAULT_WAREHOUSE_PATH,
) -> dict[str, Any]:
    """幂等写入宏观 PIT 序列（缺省 available_date 严格设为 obs_date + 1 天，杜绝美东盘中前视）。"""
    if isinstance(records, Mapping):
        rec_list: list[Mapping[str, Any]] = [records]
    else:
        rec_list = [r for r in records if isinstance(r, Mapping)]
    eff_db = Path(db_path)
    if not rec_list:
        return {"ok": True, "upserted": 0, "series_ids": [], "db_path": str(eff_db)}

    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
    rows: list[tuple[Any, ...]] = []
    series_set: set[str] = set()
    for rec in rec_list:
        sid = str(rec.get("series_id") or "").strip().upper()
        obs_day = _normalize_iso_date(rec.get("obs_date"))
        val = _opt_finite_float(rec.get("value"))
        if not sid or obs_day is None or val is None:
            continue
        avail_day = _normalize_iso_date(rec.get("available_date"))
        if avail_day is None:
            avail_day = (date.fromisoformat(obs_day) + timedelta(days=1)).isoformat()
        source = str(rec.get("source") or "fred_csv").strip()
        updated = str(rec.get("updated_utc") or now_iso).strip()
        rows.append((sid, obs_day, avail_day, float(val), source, updated))
        series_set.add(sid)

    if not rows:
        return {"ok": True, "upserted": 0, "series_ids": [], "db_path": str(eff_db)}

    with warehouse_connection(eff_db) as con:
        con.executemany(
            """
            INSERT OR REPLACE INTO macro_pit_series (
                series_id, obs_date, available_date, value, source, updated_utc
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            rows,
        )
    _invalidate_research_caches(eff_db)
    return {
        "ok": True,
        "upserted": len(rows),
        "series_ids": sorted(series_set),
        "db_path": str(eff_db),
    }


def query_macro_pit_series(
    series_ids: str | Sequence[str] | None = None,
    *,
    as_of_date: str | None = None,
    limit: int = 5000,
    db_path: Path = DEFAULT_WAREHOUSE_PATH,
) -> dict[str, list[dict[str, Any]]]:
    """严格 PIT 查询宏观时间序列（若指定 as_of_date 强制 WHERE available_date <= ?）。"""
    eff_db = Path(db_path)
    if not eff_db.is_file():
        return {}
    sids = _normalize_filter_tokens(series_ids)
    if sids is not None and len(sids) == 0:
        return {}
    cutoff = _normalize_iso_date(as_of_date) if as_of_date is not None else None
    lim = max(1, min(50000, int(limit)))

    clauses: list[str] = []
    params: list[Any] = []
    if sids:
        placeholders = ", ".join(["?"] * len(sids))
        clauses.append(f"series_id IN ({placeholders})")
        params.extend(sids)
    if cutoff is not None:
        clauses.append("available_date <= ?")
        params.append(cutoff)
    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    sql = (
        "SELECT series_id, obs_date, available_date, value, source "
        f"FROM macro_pit_series {where_sql} "
        "QUALIFY ROW_NUMBER() OVER (PARTITION BY series_id ORDER BY obs_date DESC) <= ? "
        "ORDER BY series_id ASC, obs_date ASC"
    )
    params.append(lim)

    with warehouse_connection(eff_db) as con:
        fetched = con.execute(sql, params).fetchall()

    out: dict[str, list[dict[str, Any]]] = {}
    for sid, obs_day, avail_day, val, src in fetched:
        avail_norm = _normalize_iso_date(avail_day) or str(avail_day)[:10]
        try:
            avail_ts = _iso_date_to_utc_ts(avail_norm)
        except ValueError:
            avail_ts = 0
        out.setdefault(str(sid), []).append(
            {
                "obs_date": str(obs_day),
                "available_date": avail_norm,
                "available_ts": avail_ts,
                "value": float(val),
                "source": str(src or ""),
            }
        )
    return out


def upsert_sec_pit_filings(
    records: Mapping[str, Any] | Sequence[Mapping[str, Any]],
    *,
    db_path: Path = DEFAULT_WAREHOUSE_PATH,
) -> dict[str, Any]:
    """幂等写入 SEC EDGAR PIT 公告记录（8-K / Form 4，以精确 filed_date 落地）。"""
    if isinstance(records, Mapping):
        rec_list: list[Mapping[str, Any]] = [records]
    else:
        rec_list = [r for r in records if isinstance(r, Mapping)]
    eff_db = Path(db_path)
    if not rec_list:
        return {"ok": True, "upserted": 0, "symbols": [], "db_path": str(eff_db)}

    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
    rows: list[tuple[Any, ...]] = []
    sym_set: set[str] = set()
    for rec in rec_list:
        sym = str(rec.get("symbol") or "").strip().upper()
        form_type = str(rec.get("form_type") or "").strip().upper()
        filed_day = _normalize_iso_date(rec.get("filed_date") or rec.get("filing_date"))
        acc_no = str(rec.get("accession_no") or rec.get("accession") or "").strip()
        if not sym or not form_type or filed_day is None or not acc_no:
            continue
        raw_items = rec.get("items")
        if isinstance(raw_items, (list, tuple, set)):
            items_str = ",".join(str(x).strip() for x in raw_items if str(x).strip())
        else:
            items_str = str(raw_items or "").strip()
        net_insider = _opt_finite_float(rec.get("net_insider_usd"))
        sentiment = str(rec.get("sentiment_tag") or "").strip()
        source = str(rec.get("source") or "sec_edgar").strip()
        updated = str(rec.get("updated_utc") or now_iso).strip()
        rows.append((sym, form_type, filed_day, acc_no, items_str, net_insider, sentiment, source, updated))
        sym_set.add(sym)

    if not rows:
        return {"ok": True, "upserted": 0, "symbols": [], "db_path": str(eff_db)}

    with warehouse_connection(eff_db) as con:
        con.executemany(
            """
            INSERT OR REPLACE INTO sec_pit_filings (
                symbol, form_type, filed_date, accession_no,
                items, net_insider_usd, sentiment_tag, source, updated_utc
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )
    _invalidate_research_caches(eff_db)
    return {
        "ok": True,
        "upserted": len(rows),
        "symbols": sorted(sym_set),
        "db_path": str(eff_db),
    }


def query_sec_pit_filings(
    symbols: str | Sequence[str] | None = None,
    *,
    as_of_date: str | None = None,
    limit: int = 500,
    db_path: Path = DEFAULT_WAREHOUSE_PATH,
) -> list[dict[str, Any]]:
    """严格 PIT 查询 SEC 公告记录（若指定 as_of_date 强制 WHERE filed_date <= ?）。"""
    eff_db = Path(db_path)
    if not eff_db.is_file():
        return []
    syms = _normalize_filter_tokens(symbols)
    if syms is not None and len(syms) == 0:
        return []
    cutoff = _normalize_iso_date(as_of_date) if as_of_date is not None else None
    lim = max(1, min(10000, int(limit)))

    clauses: list[str] = []
    params: list[Any] = []
    if syms:
        placeholders = ", ".join(["?"] * len(syms))
        clauses.append(f"symbol IN ({placeholders})")
        params.extend(syms)
    if cutoff is not None:
        clauses.append("filed_date <= ?")
        params.append(cutoff)
    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    sql = (
        "SELECT symbol, form_type, filed_date, accession_no, "
        "items, net_insider_usd, sentiment_tag, source, updated_utc "
        f"FROM sec_pit_filings {where_sql} "
        "ORDER BY filed_date DESC, symbol ASC, accession_no DESC "
        "LIMIT ?"
    )
    params.append(lim)

    cols = (
        "symbol",
        "form_type",
        "filed_date",
        "accession_no",
        "items",
        "net_insider_usd",
        "sentiment_tag",
        "source",
        "updated_utc",
    )
    with warehouse_connection(eff_db) as con:
        fetched = con.execute(sql, params).fetchall()
    return [dict(zip(cols, row)) for row in fetched]


def upsert_sec_structured_events(
    records: Mapping[str, Any] | Sequence[Mapping[str, Any]],
    *,
    db_path: Path = DEFAULT_WAREHOUSE_PATH,
) -> dict[str, Any]:
    """幂等写入 SEC 结构化 PIT 事件（Form 4 真买入/卖出与 8-K 结构化事件，缺 available_date 强制 filed_date + 1 天防前视）。"""
    if isinstance(records, Mapping):
        rec_list: list[Mapping[str, Any]] = [records]
    else:
        rec_list = [r for r in records if isinstance(r, Mapping)]
    eff_db = Path(db_path)
    if not rec_list:
        return {"ok": True, "upserted": 0, "symbols": [], "db_path": str(eff_db)}

    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
    rows: list[tuple[Any, ...]] = []
    sym_set: set[str] = set()
    for rec in rec_list:
        sym = str(rec.get("symbol") or "").strip().upper()
        form_type = str(rec.get("form_type") or "").strip().upper()
        filed_day = _normalize_iso_date(rec.get("filed_date") or rec.get("filing_date"))
        acc_no = str(rec.get("accession_no") or rec.get("accession") or "").strip()
        event_type = str(rec.get("event_type") or "").strip().upper()
        if not sym or not form_type or filed_day is None or not acc_no or not event_type:
            continue

        avail_day = _normalize_iso_date(rec.get("available_date"))
        if avail_day is None or avail_day <= filed_day:
            avail_day = (date.fromisoformat(filed_day) + timedelta(days=1)).isoformat()

        raw_pol = _opt_finite_float(rec.get("polarity"))
        polarity = max(-1.0, min(1.0, float(raw_pol))) if raw_pol is not None else 0.0
        raw_conf = _opt_finite_float(rec.get("confidence"))
        confidence = max(0.0, min(1.0, float(raw_conf))) if raw_conf is not None else 0.5
        net_insider = _opt_finite_float(rec.get("net_insider_usd"))
        raw_role = rec.get("insider_role")
        insider_role = str(raw_role).strip()[:80] if raw_role is not None and str(raw_role).strip() else None
        raw_ext = rec.get("extractor")
        extractor = str(raw_ext).strip()[:64] if raw_ext is not None and str(raw_ext).strip() else "rule_deterministic"
        raw_sum = rec.get("summary")
        summary = str(raw_sum).strip()[:500] if raw_sum is not None and str(raw_sum).strip() else ""
        updated = str(rec.get("updated_utc") or now_iso).strip()

        rows.append(
            (
                sym,
                form_type,
                filed_day,
                avail_day,
                acc_no,
                event_type,
                polarity,
                confidence,
                net_insider,
                insider_role,
                extractor,
                summary,
                updated,
            )
        )
        sym_set.add(sym)

    if not rows:
        return {"ok": True, "upserted": 0, "symbols": [], "db_path": str(eff_db)}

    with warehouse_connection(eff_db) as con:
        con.executemany(
            """
            INSERT OR REPLACE INTO sec_structured_events (
                symbol, form_type, filed_date, available_date, accession_no,
                event_type, polarity, confidence, net_insider_usd, insider_role,
                extractor, summary, updated_utc
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )
    _invalidate_research_caches(eff_db)
    return {
        "ok": True,
        "upserted": len(rows),
        "symbols": sorted(sym_set),
        "db_path": str(eff_db),
    }


def query_sec_structured_events(
    symbols: str | Sequence[str] | None = None,
    *,
    as_of_date: str | None = None,
    event_types: str | Sequence[str] | None = None,
    limit: int = 2000,
    db_path: Path = DEFAULT_WAREHOUSE_PATH,
) -> list[dict[str, Any]]:
    """严格 PIT 查询 SEC 结构化事件（as_of_date 非空时强制 WHERE available_date <= ?；返回含 available_ts UTC 整秒）。"""
    eff_db = Path(db_path)
    if not eff_db.is_file():
        return []
    syms = _normalize_filter_tokens(symbols)
    if syms is not None and len(syms) == 0:
        return []
    etypes = _normalize_filter_tokens(event_types)
    if etypes is not None and len(etypes) == 0:
        return []

    cutoff: str | None = None
    if as_of_date is not None:
        cutoff = _normalize_iso_date(as_of_date)
        if cutoff is None:
            return []
    lim = max(1, min(50000, int(limit)))

    clauses: list[str] = []
    params: list[Any] = []
    if syms:
        placeholders = ", ".join(["?"] * len(syms))
        clauses.append(f"symbol IN ({placeholders})")
        params.extend(syms)
    if etypes:
        placeholders = ", ".join(["?"] * len(etypes))
        clauses.append(f"UPPER(event_type) IN ({placeholders})")
        params.extend(etypes)
    if cutoff is not None:
        clauses.append("available_date <= ?")
        params.append(cutoff)
    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    sql = (
        "SELECT symbol, form_type, filed_date, available_date, accession_no, "
        "event_type, polarity, confidence, net_insider_usd, insider_role, "
        "extractor, summary, updated_utc "
        f"FROM sec_structured_events {where_sql} "
        "ORDER BY available_date DESC, filed_date DESC, symbol ASC, accession_no DESC "
        "LIMIT ?"
    )
    params.append(lim)

    cols = (
        "symbol",
        "form_type",
        "filed_date",
        "available_date",
        "accession_no",
        "event_type",
        "polarity",
        "confidence",
        "net_insider_usd",
        "insider_role",
        "extractor",
        "summary",
        "updated_utc",
    )
    with warehouse_connection(eff_db) as con:
        fetched = con.execute(sql, params).fetchall()

    out: list[dict[str, Any]] = []
    for row in fetched:
        item = dict(zip(cols, row))
        avail_norm = _normalize_iso_date(item.get("available_date")) or str(item.get("available_date") or "")[:10]
        try:
            avail_ts = _iso_date_to_utc_ts(avail_norm)
        except ValueError:
            avail_ts = 0
        item["available_date"] = avail_norm
        item["available_ts"] = int(avail_ts)
        item["polarity"] = float(item["polarity"])
        item["confidence"] = float(item["confidence"])
        if item["net_insider_usd"] is not None:
            item["net_insider_usd"] = float(item["net_insider_usd"])
        out.append(item)
    return out


def upsert_tradfi_shadow_perp_snapshots(
    records: Mapping[str, Any] | Sequence[Mapping[str, Any]],
    *,
    db_path: Path = DEFAULT_WAREHOUSE_PATH,
) -> dict[str, Any]:
    """幂等写入美股 7x24 加密影子永续 L2/基差/费率探针快照。"""
    if isinstance(records, Mapping):
        rec_list: list[Mapping[str, Any]] = [records]
    else:
        rec_list = [r for r in records if isinstance(r, Mapping)]
    eff_db = Path(db_path)
    if not rec_list:
        return {"ok": True, "upserted": 0, "symbols": [], "db_path": str(eff_db)}

    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
    rows: list[tuple[Any, ...]] = []
    sym_set: set[str] = set()
    for rec in rec_list:
        captured = str(rec.get("captured_utc") or now_iso).strip()
        day_val = _normalize_iso_date(rec.get("as_of_date")) or _normalize_iso_date(captured)
        us_sym = str(rec.get("us_symbol") or "").strip().upper()
        perp_sym = str(rec.get("perp_symbol") or "").strip().upper()
        venue = str(rec.get("venue") or "binance").strip().lower()
        if not captured or day_val is None or not us_sym or not perp_sym or not venue:
            continue
        phase = str(rec.get("session_phase") or "").strip().upper()
        rows.append(
            (
                captured,
                day_val,
                us_sym,
                perp_sym,
                venue,
                phase,
                float(_opt_finite_float(rec.get("mark_price")) or 0.0),
                float(_opt_finite_float(rec.get("basis_bps")) or 0.0),
                float(_opt_finite_float(rec.get("funding_rate_pct")) or 0.0),
                float(_opt_finite_float(rec.get("oi_usd")) or 0.0),
                float(_opt_finite_float(rec.get("l2_ofi_top20")) or 0.0),
                float(_opt_finite_float(rec.get("bid_depth_usd")) or 0.0),
                float(_opt_finite_float(rec.get("ask_depth_usd")) or 0.0),
                float(_opt_finite_float(rec.get("spread_bps")) or 0.0),
            )
        )
        sym_set.add(us_sym)

    if not rows:
        return {"ok": True, "upserted": 0, "symbols": [], "db_path": str(eff_db)}

    with warehouse_connection(eff_db) as con:
        con.executemany(
            """
            INSERT OR REPLACE INTO tradfi_shadow_perp_snapshots (
                captured_utc, as_of_date, us_symbol, perp_symbol, venue, session_phase,
                mark_price, basis_bps, funding_rate_pct, oi_usd,
                l2_ofi_top20, bid_depth_usd, ask_depth_usd, spread_bps
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )
    _invalidate_research_caches(eff_db)
    return {
        "ok": True,
        "upserted": len(rows),
        "symbols": sorted(sym_set),
        "db_path": str(eff_db),
    }


def query_tradfi_shadow_perp_snapshots(
    us_symbols: str | Sequence[str] | None = None,
    *,
    as_of_date: str | None = None,
    limit: int = 500,
    db_path: Path = DEFAULT_WAREHOUSE_PATH,
) -> dict[str, Any]:
    """严格 PIT 查询美股 7x24 加密影子永续 L2 探针快照（as_of_date 严格 <=）。"""
    empty: dict[str, Any] = {
        "ok": True,
        "rows": [],
        "distinct_dates": 0,
        "latest_captured_utc": None,
        "symbols": [],
        "non_rth_rows": 0,
    }
    eff_db = Path(db_path)
    if not eff_db.is_file():
        return empty
    syms = _normalize_filter_tokens(us_symbols)
    if syms is not None and len(syms) == 0:
        return empty
    cutoff = _normalize_iso_date(as_of_date) if as_of_date is not None else None
    lim = max(1, min(10000, int(limit)))

    clauses: list[str] = []
    params: list[Any] = []
    if syms:
        placeholders = ", ".join(["?"] * len(syms))
        clauses.append(f"us_symbol IN ({placeholders})")
        params.extend(syms)
    if cutoff is not None:
        clauses.append("as_of_date <= ?")
        params.append(cutoff)
    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""

    agg_sql = (
        "SELECT COUNT(DISTINCT as_of_date), MAX(captured_utc), "
        "COALESCE(SUM(CASE WHEN UPPER(COALESCE(session_phase, '')) <> 'RTH' THEN 1 ELSE 0 END), 0) "
        f"FROM tradfi_shadow_perp_snapshots {where_sql}"
    )
    syms_sql = f"SELECT DISTINCT us_symbol FROM tradfi_shadow_perp_snapshots {where_sql} ORDER BY us_symbol ASC"
    rows_sql = (
        "SELECT captured_utc, as_of_date, us_symbol, perp_symbol, venue, session_phase, "
        "mark_price, basis_bps, funding_rate_pct, oi_usd, "
        "l2_ofi_top20, bid_depth_usd, ask_depth_usd, spread_bps "
        f"FROM tradfi_shadow_perp_snapshots {where_sql} "
        "ORDER BY captured_utc DESC, us_symbol ASC "
        "LIMIT ?"
    )
    cols = (
        "captured_utc",
        "as_of_date",
        "us_symbol",
        "perp_symbol",
        "venue",
        "session_phase",
        "mark_price",
        "basis_bps",
        "funding_rate_pct",
        "oi_usd",
        "l2_ofi_top20",
        "bid_depth_usd",
        "ask_depth_usd",
        "spread_bps",
    )

    with warehouse_connection(eff_db) as con:
        agg_row = con.execute(agg_sql, params).fetchone()
        sym_rows = con.execute(syms_sql, params).fetchall()
        fetched = con.execute(rows_sql, [*params, lim]).fetchall()

    distinct_dates = int(agg_row[0] or 0) if agg_row else 0
    latest_utc = str(agg_row[1]) if (agg_row and agg_row[1]) else None
    non_rth_rows = int(agg_row[2] or 0) if agg_row else 0
    return {
        "ok": True,
        "rows": [dict(zip(cols, row)) for row in fetched],
        "distinct_dates": distinct_dates,
        "latest_captured_utc": latest_utc,
        "symbols": [str(r[0]) for r in sym_rows if r and r[0]],
        "non_rth_rows": non_rth_rows,
    }


def get_altdata_warehouse_summary(
    *,
    db_path: Path = DEFAULT_WAREHOUSE_PATH,
) -> dict[str, Any]:
    """只读汇总非 K 线 PIT 数据底座（OPRA 期权、美股影子永续 L2、FRED 宏观、SEC 公告、加密真实 OI/FR 覆盖率）。"""
    eff_db = Path(db_path)
    base: dict[str, Any] = {
        "ok": True,
        "db_exists": eff_db.is_file(),
        "db_path": str(eff_db),
        "opra_days": 0,
        "opra_rows": 0,
        "opra_latest_date": None,
        "shadow_perp_days": 0,
        "shadow_perp_rows": 0,
        "shadow_perp_non_rth_rows": 0,
        "shadow_perp_latest_utc": None,
        "shadow_perp_latest_phase": None,
        "shadow_perp_latest_by_symbol": {},
        "macro_series_counts": {},
        "macro_latest": {},
        "yield_curve_2s10s_bps": None,
        "hy_oas_pct": None,
        "vix_close": None,
        "sec_filings_count": 0,
        "sec_latest_filed_date": None,
        "sec_structured_events_count": 0,
        "sec_structured_latest_date": None,
        "crypto_4h_oi_coverage_pct": 0.0,
        "crypto_4h_fr_coverage_pct": 0.0,
        "crypto_1h_oi_coverage_pct": 0.0,
    }
    if not eff_db.is_file():
        return base

    with warehouse_connection(eff_db) as con:
        opra_row = con.execute(
            "SELECT COUNT(DISTINCT as_of_date), COUNT(*), MAX(as_of_date) FROM options_surface_snapshots"
        ).fetchone()
        if opra_row:
            base["opra_days"] = int(opra_row[0] or 0)
            base["opra_rows"] = int(opra_row[1] or 0)
            base["opra_latest_date"] = str(opra_row[2]) if opra_row[2] else None

        sp_agg = con.execute(
            "SELECT COUNT(DISTINCT as_of_date), COUNT(*), MAX(captured_utc), "
            "COALESCE(SUM(CASE WHEN UPPER(COALESCE(session_phase, '')) <> 'RTH' THEN 1 ELSE 0 END), 0) "
            "FROM tradfi_shadow_perp_snapshots"
        ).fetchone()
        if sp_agg:
            base["shadow_perp_days"] = int(sp_agg[0] or 0)
            base["shadow_perp_rows"] = int(sp_agg[1] or 0)
            base["shadow_perp_latest_utc"] = str(sp_agg[2]) if sp_agg[2] else None
            base["shadow_perp_non_rth_rows"] = int(sp_agg[3] or 0)

        sp_latest_rows = con.execute(
            """
            SELECT us_symbol, perp_symbol, venue, captured_utc, as_of_date, session_phase,
                   mark_price, basis_bps, funding_rate_pct, oi_usd,
                   l2_ofi_top20, bid_depth_usd, ask_depth_usd, spread_bps
            FROM tradfi_shadow_perp_snapshots
            QUALIFY ROW_NUMBER() OVER (PARTITION BY us_symbol ORDER BY captured_utc DESC, venue ASC) = 1
            ORDER BY us_symbol ASC
            """
        ).fetchall()
        sp_cols = (
            "us_symbol",
            "perp_symbol",
            "venue",
            "captured_utc",
            "as_of_date",
            "session_phase",
            "mark_price",
            "basis_bps",
            "funding_rate_pct",
            "oi_usd",
            "l2_ofi_top20",
            "bid_depth_usd",
            "ask_depth_usd",
            "spread_bps",
        )
        latest_by_sym: dict[str, dict[str, Any]] = {}
        latest_phase: str | None = None
        latest_ts_seen = ""
        for r in sp_latest_rows:
            item = dict(zip(sp_cols, r))
            us_sym = str(item["us_symbol"])
            latest_by_sym[us_sym] = item
            cap = str(item.get("captured_utc") or "")
            if cap >= latest_ts_seen:
                latest_ts_seen = cap
                latest_phase = str(item.get("session_phase") or "") or None
        base["shadow_perp_latest_by_symbol"] = latest_by_sym
        base["shadow_perp_latest_phase"] = latest_phase

        macro_cnt_rows = con.execute(
            "SELECT series_id, COUNT(*) FROM macro_pit_series GROUP BY series_id ORDER BY series_id ASC"
        ).fetchall()
        base["macro_series_counts"] = {str(r[0]): int(r[1] or 0) for r in macro_cnt_rows if r and r[0]}

        macro_latest_rows = con.execute(
            """
            SELECT series_id, obs_date, available_date, value, source
            FROM macro_pit_series
            QUALIFY ROW_NUMBER() OVER (PARTITION BY series_id ORDER BY obs_date DESC) = 1
            ORDER BY series_id ASC
            """
        ).fetchall()
        macro_latest: dict[str, dict[str, Any]] = {}
        for sid, obs_d, avail_d, val, src in macro_latest_rows:
            macro_latest[str(sid)] = {
                "obs_date": str(obs_d),
                "available_date": str(avail_d),
                "value": float(val),
                "source": str(src or ""),
            }
        base["macro_latest"] = macro_latest
        if "DGS10" in macro_latest and "DGS2" in macro_latest:
            base["yield_curve_2s10s_bps"] = round(
                (float(macro_latest["DGS10"]["value"]) - float(macro_latest["DGS2"]["value"])) * 100.0,
                2,
            )
        if "BAMLH0A0HYM2" in macro_latest:
            base["hy_oas_pct"] = round(float(macro_latest["BAMLH0A0HYM2"]["value"]), 4)
        if "VIXCLS" in macro_latest:
            base["vix_close"] = round(float(macro_latest["VIXCLS"]["value"]), 4)

        sec_row = con.execute("SELECT COUNT(*), MAX(filed_date) FROM sec_pit_filings").fetchone()
        if sec_row:
            base["sec_filings_count"] = int(sec_row[0] or 0)
            base["sec_latest_filed_date"] = str(sec_row[1]) if sec_row[1] else None

        sec_ev_row = con.execute(
            "SELECT COUNT(*), MAX(available_date) FROM sec_structured_events"
        ).fetchone()
        if sec_ev_row:
            base["sec_structured_events_count"] = int(sec_ev_row[0] or 0)
            base["sec_structured_latest_date"] = str(sec_ev_row[1]) if sec_ev_row[1] else None

        cov_rows = con.execute(
            """
            SELECT interval,
                   COUNT(*) AS total_bars,
                   COALESCE(SUM(CASE WHEN oi_usd > 0 OR oi > 0 THEN 1 ELSE 0 END), 0) AS oi_bars,
                   COALESCE(SUM(CASE WHEN ABS(funding_rate) > 1e-9 THEN 1 ELSE 0 END), 0) AS fr_bars
            FROM rich_bars
            WHERE market = 'crypto' AND interval IN ('4h', '1h')
            GROUP BY interval
            """
        ).fetchall()
        for iv, tot, oi_b, fr_b in cov_rows:
            total_n = int(tot or 0)
            if total_n <= 0:
                continue
            iv_s = str(iv).lower()
            oi_pct = round(100.0 * float(oi_b or 0) / float(total_n), 2)
            fr_pct = round(100.0 * float(fr_b or 0) / float(total_n), 2)
            if iv_s == "4h":
                base["crypto_4h_oi_coverage_pct"] = oi_pct
                base["crypto_4h_fr_coverage_pct"] = fr_pct
            elif iv_s == "1h":
                base["crypto_1h_oi_coverage_pct"] = oi_pct

    return base
