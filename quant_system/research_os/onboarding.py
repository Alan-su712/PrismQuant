"""PrismQuant 数据 onboarding：确定性演示数据仓、真实行情同步与覆盖状态查询。

设计原则
--------
- ``init --demo`` 只写入合成数据（source=offline_deterministic_benchmark），
  绝不伪装成实盘行情；每次执行会先清理同标的的旧演示行，保证可重复执行。
- 默认不覆盖已有真实数据（需要 ``force=True``），避免误伤已同步的数据仓。
- ``sync`` 走统一 K 线服务，单标的带硬截止（守护线程），网络不通时返回清晰错误
  而不是把 CLI 挂死。
- 这里只做数据准备，不触碰交易/风控逻辑；所有函数可在测试中用临时 DuckDB 单测。
"""

from __future__ import annotations

import hashlib
import math
import random
import threading
import time
from pathlib import Path
from typing import Any, Callable, Sequence

from quant_system.research_os.data_warehouse import (
    CRYPTO_RICH_UNIVERSE,
    DEFAULT_WAREHOUSE_PATH,
    TRADFI_RICH_UNIVERSE,
    get_warehouse_status,
    upsert_rich_bars,
    warehouse_connection,
)

DEMO_SOURCE = "offline_deterministic_benchmark"
DEMO_CRYPTO_SYMBOLS: tuple[str, ...] = tuple(CRYPTO_RICH_UNIVERSE)
DEMO_TRADFI_SYMBOLS: tuple[str, ...] = tuple(TRADFI_RICH_UNIVERSE[:12])
SYNC_DEADLINE_SECONDS = 20.0

_INTERVAL_SECONDS: dict[str, int] = {
    "1m": 60,
    "5m": 300,
    "15m": 900,
    "30m": 1800,
    "1h": 3600,
    "4h": 14400,
    "1d": 86400,
}


def normalize_market(market: str) -> str:
    """把用户输入的 market 归一化为 ``crypto`` / ``tradfi``。"""
    mkt = str(market or "crypto").strip().lower()
    if mkt in {"tradfi", "us_equity", "equity", "stock", "stocks"}:
        return "tradfi"
    return "crypto"


def default_symbols(market: str) -> tuple[str, ...]:
    """返回该市场的内置演示/同步标的列表。"""
    return DEMO_TRADFI_SYMBOLS if normalize_market(market) == "tradfi" else DEMO_CRYPTO_SYMBOLS


def _interval_seconds(interval: str) -> int:
    return _INTERVAL_SECONDS.get(str(interval or "15m").strip().lower(), 900)


def _bar_timestamp_now(interval: str) -> int:
    step = _interval_seconds(interval)
    return (int(time.time()) // step) * step


def demo_candles(symbol: str, interval: str = "15m", count: int = 1200, *, market: str = "crypto") -> list[dict[str, Any]]:
    """生成确定性合成 K 线（同一 symbol/interval/count 输出稳定）。

    加密标的复用 Research OS 的相关性基准生成器（带订单流/OI/资金费率字段），
    美股标的用同族 GBM 生成 OHLCV；两者都会把 source 标成演示数据。
    """
    sym = str(symbol or "BTCUSDT").strip().upper()
    iv = str(interval or "15m").strip().lower()
    n = max(60, int(count))
    mkt = normalize_market(market)
    if mkt == "crypto":
        from quant_system.research_os.service import generate_deterministic_benchmark_candles

        bars = generate_deterministic_benchmark_candles(sym, iv, n)
        if len(bars) > n:
            bars = bars[-n:]
        return [{**bar, "source": DEMO_SOURCE} for bar in bars]

    step = _interval_seconds(iv)
    end_ts = _bar_timestamp_now(iv)
    seed = int(hashlib.sha256(f"{sym}:{iv}:{n}".encode("utf-8")).hexdigest()[:16], 16)
    rng = random.Random(seed)
    base_price = 80.0 + (seed % 420)
    price = base_price
    out: list[dict[str, Any]] = []
    for i in range(n):
        drift = 0.00035 * math.sin(i / 180.0) + 0.00008
        shock = rng.gauss(0.0, 0.0042)
        prev = price
        price = max(1.0, prev * math.exp(drift + shock))
        hi = max(prev, price) * (1.0 + abs(rng.gauss(0.0, 0.0015)))
        lo = min(prev, price) * (1.0 - abs(rng.gauss(0.0, 0.0015)))
        vol = max(1.0, rng.gauss(900_000.0, 120_000.0))
        out.append(
            {
                "t": int(end_ts - (n - 1 - i) * step),
                "o": round(prev, 4),
                "h": round(hi, 4),
                "l": round(lo, 4),
                "c": round(price, 4),
                "v": round(vol, 2),
                "qv": round(vol * price, 2),
                "n": int(max(1, vol // 120)),
                "source": DEMO_SOURCE,
            }
        )
    return out


def _purge_demo_rows(db_path: Path, market: str, symbol: str, interval: str) -> int:
    """删除同标的旧演示行，保证 ``init --demo`` 可重复执行不膨胀。"""
    if not Path(db_path).is_file():
        return 0
    mkt = normalize_market(market)
    with warehouse_connection(db_path) as con:
        before = con.execute(
            "SELECT COUNT(*) FROM rich_bars WHERE market=? AND symbol=? AND interval=? AND source=?",
            [mkt, str(symbol).upper(), str(interval).lower(), DEMO_SOURCE],
        ).fetchone()[0]
        con.execute(
            "DELETE FROM rich_bars WHERE market=? AND symbol=? AND interval=? AND source=?",
            [mkt, str(symbol).upper(), str(interval).lower(), DEMO_SOURCE],
        )
    return int(before or 0)


def _existing_sources(db_path: Path) -> dict[tuple[str, str, str], str]:
    if not Path(db_path).is_file():
        return {}
    status = get_warehouse_status(db_path=db_path)
    return {
        (str(d.get("market")), str(d.get("symbol")), str(d.get("interval"))): str(d.get("source") or "")
        for d in status.get("datasets") or []
    }


def init_demo_warehouse(
    *,
    market: str = "crypto",
    interval: str = "15m",
    bars: int = 1200,
    symbols: Sequence[str] | None = None,
    db_path: Path | str = DEFAULT_WAREHOUSE_PATH,
    force: bool = False,
) -> dict[str, Any]:
    """把确定性演示数据写入本机 DuckDB 富数据仓。"""
    mkt = normalize_market(market)
    iv = str(interval or "15m").strip().lower()
    db = Path(db_path)
    syms = tuple(str(s).strip().upper() for s in (symbols or default_symbols(mkt)) if str(s).strip())
    existing = _existing_sources(db)
    written: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    for sym in syms:
        prev_source = existing.get((mkt, sym, iv), "")
        if prev_source and prev_source != DEMO_SOURCE and not force:
            skipped.append({"symbol": sym, "reason": f"已存在真实数据（{prev_source}），未覆盖；需要覆盖请加 --force"})
            continue
        _purge_demo_rows(db, mkt, sym, iv)
        candles = demo_candles(sym, iv, bars, market=mkt)
        if not candles:
            skipped.append({"symbol": sym, "reason": "演示数据生成失败"})
            continue
        res = upsert_rich_bars(mkt, sym, iv, candles, db_path=db, source=DEMO_SOURCE)
        written.append(
            {
                "symbol": sym,
                "bars": int(res.get("inserted") or 0),
                "total_bars": int(res.get("total_bars") or 0),
                "richness": str((res.get("richness") or {}).get("level") or ""),
            }
        )
    status = get_warehouse_status(db_path=db)
    return {
        "ok": bool(written),
        "market": mkt,
        "interval": iv,
        "db_path": str(db),
        "source": DEMO_SOURCE,
        "is_synthetic": True,
        "written": written,
        "skipped": skipped,
        "total_rows": int(status.get("total_rows") or 0),
        "symbol_count": int(status.get("symbol_count") or 0),
        "note_zh": "演示数据为确定性合成行情，仅用于 onboarding 与 UI 体验，禁止作为实盘依据。",
    }


def _call_with_deadline(fn: Callable[[], Any], timeout_s: float) -> Any:
    box: dict[str, Any] = {}
    done = threading.Event()

    def _run() -> None:
        try:
            box["value"] = fn()
        except BaseException as exc:  # noqa: BLE001 - 透传给调用方
            box["error"] = exc
        finally:
            done.set()

    threading.Thread(target=_run, name="pq-data-onboarding-fetch", daemon=True).start()
    if not done.wait(max(1.0, float(timeout_s))):
        raise TimeoutError(f"数据拉取超过 {timeout_s:.0f}s 硬截止")
    if "error" in box:
        raise box["error"]
    return box.get("value")


def _default_fetcher(**kwargs: Any) -> dict[str, Any]:
    from quant_system.dashboard.kline_service import fetch_market_klines

    return fetch_market_klines(**kwargs)


def sync_rich_warehouse(
    *,
    market: str = "crypto",
    interval: str = "15m",
    limit: int = 1000,
    symbols: Sequence[str] | None = None,
    venue: str | None = None,
    db_path: Path | str = DEFAULT_WAREHOUSE_PATH,
    runtime_config_path: Path | None = None,
    secrets_path: Path | None = None,
    fetch: Callable[..., dict[str, Any]] | None = None,
    deadline_s: float = SYNC_DEADLINE_SECONDS,
) -> dict[str, Any]:
    """从数据源拉取 K 线并写入本机 DuckDB 富数据仓（逐标的硬截止）。"""
    mkt = normalize_market(market)
    iv = str(interval or "15m").strip().lower()
    db = Path(db_path)
    syms = tuple(str(s).strip().upper() for s in (symbols or default_symbols(mkt)) if str(s).strip())
    fetch_fn = fetch or _default_fetcher
    lim = max(60, min(1000, int(limit)))
    written: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []
    for sym in syms:
        try:
            res = _call_with_deadline(
                lambda sym=sym: fetch_fn(
                    market=mkt,
                    symbol=sym,
                    interval=iv,
                    venue=(str(venue).strip() or None) if venue else None,
                    limit=lim,
                    runtime_config_path=runtime_config_path,
                    secrets_path=secrets_path,
                ),
                deadline_s,
            )
        except Exception as exc:  # noqa: BLE001 - 单个标的失败不影响其它标的
            errors.append({"symbol": sym, "error": f"{type(exc).__name__}: {exc}"})
            continue
        if not isinstance(res, dict) or not res.get("ok"):
            reason = (res or {}).get("error") if isinstance(res, dict) else "invalid_response"
            errors.append({"symbol": sym, "error": str(reason or "empty_response")})
            continue
        candles = res.get("candles")
        if not isinstance(candles, list) or len(candles) < 30:
            errors.append({"symbol": sym, "error": f"K 线数量不足（{0 if not isinstance(candles, list) else len(candles)} < 30）"})
            continue
        src = str(res.get("source") or "live")
        try:
            up = upsert_rich_bars(mkt, sym, iv, candles, db_path=db, source=src)
        except Exception as exc:  # noqa: BLE001
            errors.append({"symbol": sym, "error": f"写入数据仓失败：{type(exc).__name__}: {exc}"})
            continue
        written.append(
            {
                "symbol": sym,
                "bars": int(up.get("inserted") or 0),
                "total_bars": int(up.get("total_bars") or 0),
                "source": src,
                "richness": str((up.get("richness") or {}).get("level") or ""),
            }
        )
    status = get_warehouse_status(db_path=db)
    return {
        "ok": bool(written),
        "market": mkt,
        "interval": iv,
        "db_path": str(db),
        "written": written,
        "errors": errors,
        "total_written": sum(int(w["bars"]) for w in written),
        "total_rows": int(status.get("total_rows") or 0),
        "symbol_count": int(status.get("symbol_count") or 0),
    }


def warehouse_summary(*, market: str | None = None, interval: str | None = None, db_path: Path | str = DEFAULT_WAREHOUSE_PATH) -> dict[str, Any]:
    """返回仓库覆盖摘要（供 CLI 与看板 onboarding 卡片使用）。"""
    db = Path(db_path)
    status = get_warehouse_status(market=market, interval=interval, db_path=db)
    datasets = status.get("datasets") or []
    return {
        "ok": True,
        "db_path": str(db),
        "exists": db.is_file(),
        "total_rows": int(status.get("total_rows") or 0),
        "symbol_count": int(status.get("symbol_count") or 0),
        "db_size_mb": float(status.get("db_size_mb") or 0.0),
        "datasets": datasets,
        "is_empty": not datasets,
        "has_synthetic": any(str(d.get("source") or "") == DEMO_SOURCE for d in datasets),
        "hint_zh": (
            "数据仓为空：先运行 `pquant data init --demo` 生成演示数据，"
            "或运行 `pquant data sync --market crypto` 同步真实行情。"
            if not datasets
            else ""
        ),
    }


def format_init_text(res: dict[str, Any]) -> str:
    lines = [
        f"PrismQuant 数据仓初始化 · market={res['market']} · interval={res['interval']}",
        f"  数据库: {res['db_path']}",
        f"  写入标的: {len(res['written'])} 个 · 总行数: {res['total_rows']}",
    ]
    for w in res["written"]:
        lines.append(f"    + {w['symbol']:12s} {w['bars']:5d} 根 ({w['richness']})")
    for s in res["skipped"]:
        lines.append(f"    - {s['symbol']:12s} 跳过：{s['reason']}")
    lines.append(f"  提示: {res.get('note_zh', '')}")
    return "\n".join(lines)


def format_sync_text(res: dict[str, Any]) -> str:
    lines = [
        f"PrismQuant 数据仓同步 · market={res['market']} · interval={res['interval']}",
        f"  数据库: {res['db_path']}",
        f"  成功: {len(res['written'])} 个 · 新写入 {res['total_written']} 根 · 仓库总行数 {res['total_rows']}",
    ]
    for w in res["written"]:
        lines.append(f"    + {w['symbol']:12s} {w['bars']:5d} 根 · {w['source']}")
    for e in res["errors"]:
        lines.append(f"    ! {e['symbol']:12s} 失败：{e['error']}")
    return "\n".join(lines)


def format_status_text(res: dict[str, Any]) -> str:
    lines = [
        f"PrismQuant 富数据仓状态 · {res['db_path']}",
        f"  已存在: {res['exists']} · 标的: {res['symbol_count']} · 行数: {res['total_rows']} · 大小: {res['db_size_mb']:.1f} MB",
    ]
    for d in res["datasets"][:40]:
        lines.append(
            f"    - [{d.get('market')}] {d.get('symbol'):12s} {d.get('interval'):4s} "
            f"{int(d.get('bar_count') or 0):6d} 根 · {d.get('richness_level')} · {d.get('source')}"
        )
    if res.get("is_empty"):
        lines.append(f"  提示: {res.get('hint_zh', '')}")
    return "\n".join(lines)


__all__ = [
    "DEMO_SOURCE",
    "SYNC_DEADLINE_SECONDS",
    "default_symbols",
    "demo_candles",
    "format_init_text",
    "format_status_text",
    "format_sync_text",
    "init_demo_warehouse",
    "normalize_market",
    "sync_rich_warehouse",
    "warehouse_summary",
]
