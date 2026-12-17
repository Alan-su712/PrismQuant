"""PrismQuant Research OS 2.0 — 统一富数据加载（优先 DuckDB 深度仓）、截面/动量、纯数学 CTA 与 LLM 审稿编排层。"""

from __future__ import annotations

import copy
import hashlib
import math
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

import numpy as np

from quant_system.data.market_data import fetch_market_klines
from quant_system.research_os.cross_sectional import CS_FACTOR_SPECS, run_cross_sectional_momentum_analysis
from quant_system.research_os.cta_engine import (
    run_cross_market_blind_validation,
    run_pure_math_cta_pipeline,
)
from quant_system.research_os.crypto_pit_universe import (
    adjust_bars_for_contract_splits,
    build_pit_active_windows,
    load_pit_contract_snapshots,
)
from quant_system.research_os.data_warehouse import (
    CRYPTO_BROAD_36_UNIVERSE,
    CRYPTO_RICH_UNIVERSE,
    DEFAULT_WAREHOUSE_PATH,
    TRADFI_BROAD_50_UNIVERSE,
    TRADFI_RICH_UNIVERSE,
    assess_data_richness,
    generate_correlated_universe_benchmark,
    get_symbol_date_range,
    get_warehouse_status,
    load_rich_bars_from_warehouse,
    load_rich_bars_many,
    sync_rich_universe_to_warehouse,
)
from quant_system.research_os.factor_lab import (
    PRESET_FACTORS,
    SAVED_RUNS_PATH,
    compute_factor_correlation_matrix,
    evaluate_factor_expression,
    evaluate_factor_library_with_tree,
    list_saved_factor_runs,
)
from quant_system.research_os.footprint_engine import run_footprint_analysis_service
from quant_system.research_os.hmm_regime import (
    REGIME_META,
    canonicalize_market,
    decompose_strategy_by_regime,
    fit_hmm_regimes,
)
from quant_system.research_os.llm_analyst import diagnose_research_snapshot
from quant_system.research_os.orderflow_features import (
    FEATURE_CATALOG,
    compute_extended_volume_profile,
    extract_microstructure_features,
    run_tree_feature_research,
)
from quant_system.research_os.two_stage_sim import run_two_stage_simulation


# ---------------------------------------------------------------------------
# 快速回测极速三级进程内缓存（K线切片 + 微结构特征张量 + 因果 HMM）
# 同一份数据在调参/换公式时直接零重算命中，把两阶段快速回测压至 10~30ms 级别。
# ---------------------------------------------------------------------------
_HMM_CACHE: dict[tuple[Any, ...], tuple[float, dict[str, Any]]] = {}
_HMM_CACHE_LOCK = threading.Lock()
_HMM_CACHE_TTL_S = 180.0
_HMM_CACHE_MAX = 64

_FEATURES_CACHE: dict[tuple[int, str], tuple[float, dict[str, Any]]] = {}
_FEATURES_CACHE_LOCK = threading.Lock()
_FEATURES_CACHE_TTL_S = 180.0
_FEATURES_CACHE_MAX = 32

_CANDLE_SLICE_CACHE: dict[tuple[Any, ...], tuple[float, list[dict[str, Any]], dict[str, Any]]] = {}
_CANDLE_SLICE_CACHE_LOCK = threading.Lock()
_CANDLE_SLICE_CACHE_TTL_S = 60.0
_CANDLE_SLICE_CACHE_MAX = 48

_CS_RESULT_CACHE: dict[tuple[Any, ...], tuple[float, dict[str, Any]]] = {}
_CS_RESULT_CACHE_LOCK = threading.Lock()
_CS_RESULT_CACHE_TTL_S = 90.0
_CS_RESULT_CACHE_MAX = 24

_CTA_RESULT_CACHE: dict[tuple[Any, ...], tuple[float, dict[str, Any]]] = {}
_CTA_RESULT_CACHE_LOCK = threading.Lock()
_CTA_RESULT_CACHE_TTL_S = 90.0
_CTA_RESULT_CACHE_MAX = 24


def clear_research_result_caches() -> None:
    """数据仓库同步后立即清空进程内截面/CTA 计算缓存。"""
    with _CS_RESULT_CACHE_LOCK:
        _CS_RESULT_CACHE.clear()
    with _CTA_RESULT_CACHE_LOCK:
        _CTA_RESULT_CACHE.clear()
    with _CANDLE_SLICE_CACHE_LOCK:
        _CANDLE_SLICE_CACHE.clear()


def _candles_fingerprint(candles: Sequence[Mapping[str, Any]]) -> str:
    n = len(candles)
    h = hashlib.sha1()
    h.update(int(n).to_bytes(8, "little"))
    mid_row = candles[n // 2] if n >= 3 else candles[0]
    for row in (candles[0], mid_row, candles[-1]):
        for k in ("t", "o", "h", "l", "c", "v"):
            try:
                val = float(row.get(k) or 0.0)  # type: ignore[union-attr]
            except (TypeError, ValueError):
                val = 0.0
            h.update(np.float64(val).tobytes())
    return h.hexdigest()


def _parse_date_bound(raw: str | int | float | None, *, is_end: bool = False) -> int | None:
    """将 YYYY-MM-DD / ISO 时间或 Unix 时间戳统一解析为 UTC 秒级时间戳。"""
    if raw is None:
        return None
    if isinstance(raw, (int, float)):
        v = float(raw)
        if not math.isfinite(v) or v <= 0:
            return None
        if v > 1e11:
            v /= 1000.0
        return int(v)
    s = str(raw).strip()
    if not s:
        return None
    if s.isdigit():
        v = float(s)
        return int(v / 1000.0 if v > 1e11 else v)
    try:
        if len(s) == 10 and s[4] == "-" and s[7] == "-":
            dt = datetime.strptime(s, "%Y-%m-%d").replace(tzinfo=timezone.utc)
            ts_val = int(dt.timestamp())
            return ts_val + 86399 if is_end else ts_val
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return int(dt.timestamp())
    except ValueError:
        return None


def _hmm_cache_key(
    candles: Sequence[Mapping[str, Any]],
    interval: str,
    *,
    market: str = "crypto",
    train_end: int | None = None,
    causal_only: bool = False,
) -> tuple[Any, ...]:
    return (
        str(interval),
        canonicalize_market(market),
        len(candles),
        train_end,
        bool(causal_only),
        _candles_fingerprint(candles),
    )


def _fit_hmm_cached_with_status(
    candles: Sequence[Mapping[str, Any]],
    *,
    interval: str = "15m",
    market: str = "crypto",
    **kwargs: Any,
) -> tuple[dict[str, Any], bool]:
    """带 TTL 缓存与命中状态标记的 HMM 拟合包装（K 线首中尾/长度/市场/因果切分变化即失效）。"""
    if len(candles) < 28:
        return {"ok": False}, False
    canon_mkt = canonicalize_market(market)
    key = _hmm_cache_key(
        candles,
        interval,
        market=canon_mkt,
        train_end=kwargs.get("train_end"),
        causal_only=bool(kwargs.get("causal_only", False)),
    )
    now = time.monotonic()
    with _HMM_CACHE_LOCK:
        hit = _HMM_CACHE.get(key)
        if hit is not None and (now - hit[0]) <= _HMM_CACHE_TTL_S:
            return hit[1], True
    res = fit_hmm_regimes(candles, interval=interval, market=canon_mkt, **kwargs)
    if res.get("ok"):
        with _HMM_CACHE_LOCK:
            _HMM_CACHE[key] = (now, res)
            if len(_HMM_CACHE) > _HMM_CACHE_MAX:
                for stale in list(_HMM_CACHE)[: len(_HMM_CACHE) - _HMM_CACHE_MAX]:
                    _HMM_CACHE.pop(stale, None)
    return res, False


def _fit_hmm_cached(
    candles: Sequence[Mapping[str, Any]],
    *,
    interval: str = "15m",
    **kwargs: Any,
) -> dict[str, Any]:
    res, _ = _fit_hmm_cached_with_status(candles, interval=interval, **kwargs)
    return res


def _extract_features_cached(candles: Sequence[Mapping[str, Any]]) -> tuple[dict[str, Any], bool]:
    """微结构特征张量进程内缓存（同一段 K 线切换因子公式或阈值时零重算）。"""
    key = (len(candles), _candles_fingerprint(candles))
    now = time.monotonic()
    with _FEATURES_CACHE_LOCK:
        hit = _FEATURES_CACHE.get(key)
        if hit is not None and (now - hit[0]) <= _FEATURES_CACHE_TTL_S:
            return hit[1], True
    extracted = extract_microstructure_features(candles)
    with _FEATURES_CACHE_LOCK:
        _FEATURES_CACHE[key] = (now, extracted)
        if len(_FEATURES_CACHE) > _FEATURES_CACHE_MAX:
            for stale in list(_FEATURES_CACHE)[: len(_FEATURES_CACHE) - _FEATURES_CACHE_MAX]:
                _FEATURES_CACHE.pop(stale, None)
    return extracted, False


# ---------------------------------------------------------------------------
# 实时行情回退的硬截止：半死代理/网络黑洞会让 TLS 握手长时间不返回，
# 导致研究类 HTTP 端点被网络阻塞拖死（数据仓可用时不会走到网络回退）。
# 这里给回退设一个可配置硬截止，超时直接走离线合成兜底。
# ---------------------------------------------------------------------------
_NETWORK_FALLBACK_DEADLINE_S = 6.0


def _network_fallback_deadline() -> float:
    try:
        raw = str(os.environ.get("PRISMQUANT_RESEARCH_NET_DEADLINE_S") or "").strip()
        if raw:
            return max(1.0, min(30.0, float(raw)))
    except (TypeError, ValueError):
        pass
    return _NETWORK_FALLBACK_DEADLINE_S


def _fetch_market_klines_bounded(**kwargs: Any) -> dict[str, Any]:
    """带硬截止的 fetch_market_klines 包装（守护线程不阻塞请求线程；超时抛 TimeoutError）。"""
    box: dict[str, Any] = {}
    done = threading.Event()

    def _run() -> None:
        try:
            box["value"] = fetch_market_klines(**kwargs)
        except BaseException as exc:  # noqa: BLE001
            box["error"] = exc
        finally:
            done.set()

    threading.Thread(target=_run, name="pq-research-net-fallback", daemon=True).start()
    if not done.wait(_network_fallback_deadline()):
        raise TimeoutError("实时行情回退超过硬截止，已切换离线合成兜底")
    if "error" in box:
        raise box["error"]
    return box["value"]  # type: ignore[return-value]


def generate_deterministic_benchmark_candles(
    symbol: str = "BTCUSDT",
    interval: str = "15m",
    count: int = 1500,
) -> list[dict[str, Any]]:
    """生成带真实订单流/OI/资金费率字段的确定性多体制离线基准集（严禁伪装成实盘行情）。"""
    panel = generate_correlated_universe_benchmark([symbol.upper()], interval=interval, count=max(120, int(count)))
    return panel[symbol.upper()]


def resolve_research_candles(
    *,
    market: str = "crypto",
    symbol: str = "BTCUSDT",
    interval: str = "15m",
    venue: str | None = None,
    limit: int = 1500,
    start_date: str | int | float | None = None,
    end_date: str | int | float | None = None,
    candles_override: Sequence[dict[str, Any]] | None = None,
    runtime_config_path: Path | None = None,
    secrets_path: Path | None = None,
    warehouse_path: Path = DEFAULT_WAREHOUSE_PATH,
    allow_synthetic_fallback: bool = True,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """优先从本机 DuckDB 富数据仓（含日期索引直切 + 进程内缓存）读取深度历史，不足时再查实时接口，并强制附带 L1/L2/L3 裸 K 评级。"""
    s_ts = _parse_date_bound(start_date, is_end=False)
    e_ts = _parse_date_bound(end_date, is_end=True)
    custom_filtered = s_ts is not None or e_ts is not None

    def _slice_bars_by_ts(rows: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
        if not custom_filtered:
            return list(rows)
        out: list[dict[str, Any]] = []
        for b in rows:
            bt = int(b.get("t") or 0)
            if s_ts is not None and bt < s_ts:
                continue
            if e_ts is not None and bt > e_ts:
                continue
            out.append(b)
        return out

    def _attach_range_meta(meta: dict[str, Any], bars_used: Sequence[dict[str, Any]], avail: dict[str, Any] | None = None) -> dict[str, Any]:
        if avail is not None:
            meta["available_range"] = avail
        elif bars_used:
            t0 = int(bars_used[0].get("t") or 0)
            t1 = int(bars_used[-1].get("t") or 0)
            meta["available_range"] = {
                "available": True,
                "min_ts": t0,
                "max_ts": t1,
                "min_date": datetime.fromtimestamp(t0, tz=timezone.utc).strftime("%Y-%m-%d") if t0 > 0 else "",
                "max_date": datetime.fromtimestamp(t1, tz=timezone.utc).strftime("%Y-%m-%d") if t1 > 0 else "",
                "total_bars": len(bars_used),
            }
        meta["applied_range"] = {
            "custom_filtered": custom_filtered,
            "start_date": datetime.fromtimestamp(int(bars_used[0]["t"]), tz=timezone.utc).strftime("%Y-%m-%d") if bars_used else "",
            "end_date": datetime.fromtimestamp(int(bars_used[-1]["t"]), tz=timezone.utc).strftime("%Y-%m-%d") if bars_used else "",
            "requested_start": str(start_date or ""),
            "requested_end": str(end_date or ""),
        }
        return meta

    if candles_override is not None and len(candles_override) > 0:
        all_in = list(candles_override)
        bars = _slice_bars_by_ts(all_in)
        rich = assess_data_richness(bars, interval=interval, market=market)
        t0_all = int(all_in[0].get("t") or 0)
        t1_all = int(all_in[-1].get("t") or 0)
        avail_override = {
            "available": True,
            "min_ts": t0_all,
            "max_ts": t1_all,
            "min_date": datetime.fromtimestamp(t0_all, tz=timezone.utc).strftime("%Y-%m-%d") if t0_all > 0 else "",
            "max_date": datetime.fromtimestamp(t1_all, tz=timezone.utc).strftime("%Y-%m-%d") if t1_all > 0 else "",
            "total_bars": len(all_in),
        }
        return bars, _attach_range_meta(
            {
                "market": market,
                "symbol": symbol,
                "interval": interval,
                "source": "caller_supplied",
                "is_synthetic_fallback": False,
                "richness": rich,
                "note": f"调用方传入数据 · {len(bars)} 根 · {rich['label_cn']}",
            },
            bars,
            avail_override,
        )

    lim = max(120, min(20000 if custom_filtered else 10000, int(limit)))

    # 1) 优先命中进程内 DuckDB 切片缓存（按文件 mtime_ns 失效，零脏读）
    db_mtime = 0
    if warehouse_path.is_file():
        try:
            db_mtime = int(warehouse_path.stat().st_mtime_ns)
        except OSError:
            db_mtime = 0
    slice_key = (str(warehouse_path), db_mtime, str(market).lower(), str(symbol).upper(), str(interval).lower(), lim, s_ts, e_ts)
    if db_mtime > 0:
        now_m = time.monotonic()
        with _CANDLE_SLICE_CACHE_LOCK:
            hit_c = _CANDLE_SLICE_CACHE.get(slice_key)
            if hit_c is not None and (now_m - hit_c[0]) <= _CANDLE_SLICE_CACHE_TTL_S:
                meta_copy = dict(hit_c[2])
                meta_copy["candle_cache_hit"] = True
                return hit_c[1], meta_copy

    avail_range = get_symbol_date_range(market, symbol, interval, db_path=warehouse_path) if db_mtime > 0 else None

    # 2) 优先读取本机 DuckDB 富数据仓（日期条件直接下推到 SQL 索引直切）
    wh_bars = load_rich_bars_from_warehouse(
        market,
        symbol,
        interval,
        limit=lim,
        start_ts=s_ts,
        end_ts=e_ts,
        db_path=warehouse_path,
    )
    min_accept = 60 if custom_filtered else min(lim, 300)
    if len(wh_bars) >= min_accept:
        rich = assess_data_richness(wh_bars, interval=interval, market=market)
        src = str(wh_bars[-1].get("source") or "duckdb_warehouse")
        meta = _attach_range_meta(
            {
                "market": market,
                "symbol": symbol,
                "interval": interval,
                "source": f"duckdb:{src}",
                "is_synthetic_fallback": src == "offline_deterministic_benchmark",
                "richness": rich,
                "candle_cache_hit": False,
                "note": f"DuckDB 富数据仓 ({src}) · {len(wh_bars)} 根 ({rich['span_days']} 天) · {rich['label_cn']}",
            },
            wh_bars,
            avail_range,
        )
        if db_mtime > 0:
            with _CANDLE_SLICE_CACHE_LOCK:
                _CANDLE_SLICE_CACHE[slice_key] = (time.monotonic(), wh_bars, dict(meta))
                if len(_CANDLE_SLICE_CACHE) > _CANDLE_SLICE_CACHE_MAX:
                    for stale in list(_CANDLE_SLICE_CACHE)[: len(_CANDLE_SLICE_CACHE) - _CANDLE_SLICE_CACHE_MAX]:
                        _CANDLE_SLICE_CACHE.pop(stale, None)
        return wh_bars, meta

    # 若用户显式指定了自定义日期区间但本地仓已有数据且该区间不足 60 根，直接诚实返回该切片与可用日期边界，不再慢速盲抓外网
    if custom_filtered and avail_range and avail_range.get("available"):
        rich = assess_data_richness(wh_bars, interval=interval, market=market)
        return wh_bars, _attach_range_meta(
            {
                "market": market,
                "symbol": symbol,
                "interval": interval,
                "source": "duckdb:date_range_sparse",
                "is_synthetic_fallback": False,
                "richness": rich,
                "candle_cache_hit": False,
                "note": (
                    f"自定义区间内本地仓仅 {len(wh_bars)} 根（可用范围 {avail_range['min_date']} ~ {avail_range['max_date']}，"
                    f"共 {avail_range['total_bars']} 根）"
                ),
            },
            wh_bars,
            avail_range,
        )

    # 3) 回退到实时/公共行情接口（Binance Vision 现已完整保留 12 字段订单流）
    try:
        res = _fetch_market_klines_bounded(
            market=market,
            symbol=symbol,
            interval=interval,
            venue=venue,
            limit=min(lim, 1000),
            runtime_config_path=runtime_config_path,
            secrets_path=secrets_path,
        )
        if res.get("ok") and isinstance(res.get("candles"), list) and len(res["candles"]) >= 60:
            bars = _slice_bars_by_ts(res["candles"])
            rich = assess_data_richness(bars, interval=interval, market=market)
            return bars, _attach_range_meta(
                {
                    "market": res.get("market", market),
                    "symbol": res.get("symbol", symbol),
                    "interval": res.get("interval", interval),
                    "venue": res.get("venue", venue or ""),
                    "source": str(res.get("source") or "live"),
                    "is_synthetic_fallback": False,
                    "richness": rich,
                    "candle_cache_hit": False,
                    "note": f"实时行情源 ({res.get('source', 'live')}) · {len(bars)} 根 · {rich['label_cn']}",
                },
                bars,
                avail_range,
            )
    except Exception:  # noqa: BLE001
        pass

    if not allow_synthetic_fallback:
        return [], _attach_range_meta(
            {
                "market": market,
                "symbol": symbol,
                "interval": interval,
                "source": "unavailable",
                "is_synthetic_fallback": False,
                "richness": assess_data_richness([], interval=interval, market=market),
                "note": "无法获取实时或仓内行情数据",
            },
            [],
            avail_range,
        )

    bench_all = generate_deterministic_benchmark_candles(symbol=symbol, interval=interval, count=min(lim, 2000))
    bench = _slice_bars_by_ts(bench_all)
    rich = assess_data_richness(bench, interval=interval, market=market)
    return bench, _attach_range_meta(
        {
            "market": market,
            "symbol": symbol,
            "interval": interval,
            "source": "offline_deterministic_benchmark",
            "is_synthetic_fallback": True,
            "richness": rich,
            "candle_cache_hit": False,
            "note": f"离线确定性基准数据（{len(bench)} 根，外网不可达且未同步仓时兜底，严禁作实盘决策）",
        },
        bench,
        avail_range,
    )


def resolve_universe_panel(
    *,
    market: str = "crypto",
    symbols: Sequence[str] | None = None,
    interval: str = "15m",
    limit: int = 2000,
    warehouse_path: Path = DEFAULT_WAREHOUSE_PATH,
    panel_override: Mapping[str, Sequence[dict[str, Any]]] | None = None,
    allow_synthetic_fallback: bool = True,
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, Any]]:
    """加载多标的富数据面板（供截面 + 动量双引擎和纯数学 CTA 策略使用）。"""
    raw_mkt = str(market or "crypto").strip().lower()
    is_broad50 = raw_mkt in {"tradfi_50", "us_equity_50", "broad_50"}
    is_crypto_broad = raw_mkt in {"crypto_broad", "crypto_36", "crypto_50"}
    mkt = "tradfi" if (is_broad50 or raw_mkt in {"tradfi", "us_equity"}) else "crypto"
    default_pool = (
        (CRYPTO_BROAD_36_UNIVERSE if is_crypto_broad else CRYPTO_RICH_UNIVERSE)
        if mkt == "crypto"
        else (TRADFI_BROAD_50_UNIVERSE if is_broad50 else TRADFI_RICH_UNIVERSE)
    )
    sym_list = [str(s).strip().upper() for s in (symbols or default_pool) if str(s).strip()]

    if panel_override is not None and len(panel_override) >= 4:
        clean_p = {k.upper(): list(v) for k, v in panel_override.items() if v}
        first_bars = next(iter(clean_p.values()))
        rich = assess_data_richness(first_bars, interval=interval, market=mkt)
        return clean_p, {
            "market": mkt,
            "interval": interval,
            "source": "caller_supplied_panel",
            "is_synthetic_fallback": False,
            "universe_size": len(clean_p),
            "richness": rich,
        }

    # 1) 优先从 DuckDB 富数据仓读取全标的池
    batch = load_rich_bars_many(mkt, sym_list, interval, limit=limit, db_path=warehouse_path)
    panel: dict[str, list[dict[str, Any]]] = {}
    for sym in sym_list:
        bars = batch.get(sym) or []
        if len(bars) >= 120:
            if mkt == "crypto" and sym.startswith("1000"):
                bars = adjust_bars_for_contract_splits(bars, symbol=sym, normalize_to_unit_spot=True)
            panel[sym] = bars

    if len(panel) >= 4:
        sample_bars = next(iter(panel.values()))
        rich = assess_data_richness(sample_bars, interval=interval, market=mkt)
        src = str(sample_bars[-1].get("source") or "duckdb_warehouse")
        return panel, {
            "market": mkt,
            "interval": interval,
            "source": f"duckdb:{src}",
            "is_synthetic_fallback": src == "offline_deterministic_benchmark",
            "universe_size": len(panel),
            "richness": rich,
            "note": f"DuckDB 多标的富数据仓 · {len(panel)} 标的 × {len(sample_bars)} 根 · {rich['label_cn']}",
        }

    if not allow_synthetic_fallback:
        return {}, {"market": mkt, "interval": interval, "source": "unavailable", "is_synthetic_fallback": False, "universe_size": 0}

    bench_panel = generate_correlated_universe_benchmark(sym_list[:10], interval=interval, count=min(max(600, int(limit)), 2000))
    rich = assess_data_richness(next(iter(bench_panel.values())), interval=interval, market=mkt)
    return bench_panel, {
        "market": mkt,
        "interval": interval,
        "source": "offline_deterministic_benchmark",
        "is_synthetic_fallback": True,
        "universe_size": len(bench_panel),
        "richness": rich,
        "note": f"尚未同步 DuckDB 多标的富数据仓，当前以 {len(bench_panel)} 标的确定性基准集演示；请先点击「一键同步深度富数据」。",
    }


def compute_kline_regime_overlay(
    candles: Sequence[dict[str, Any]],
    interval: str = "15m",
    market: str = "crypto",
) -> dict[str, Any]:
    if len(candles) < 28:
        return {"ok": False, "current_regime": "range", "segments": [], "regimes": []}
    hmm = _fit_hmm_cached(candles, interval=interval, market=market, n_iter=18, smooth_min_run=3)
    if not hmm.get("ok"):
        return {"ok": False, "current_regime": "range", "segments": [], "regimes": []}
    probs = [
        round(float(hmm["posteriors"][i].get(hmm["regimes"][i], 0.0)), 3)
        for i in range(len(hmm["regimes"]))
    ]
    return {
        "ok": True,
        "current_regime": hmm["current_regime"],
        "current_regime_cn": hmm["current_regime_cn"],
        "current_regime_en": hmm["current_regime_en"],
        "current_prob": hmm["current_prob"],
        "regimes": hmm["regimes"],
        "probs": probs,
        "segments": hmm["segments"],
        "regime_stats": hmm["regime_stats"],
    }


def get_research_overview(
    *,
    saved_runs_path: Path = SAVED_RUNS_PATH,
    warehouse_path: Path = DEFAULT_WAREHOUSE_PATH,
) -> dict[str, Any]:
    return {
        "ok": True,
        "version": "2.0",
        "disclaimer": "Research outputs are not trading signals",
        "preset_factors": PRESET_FACTORS,
        "cs_factor_specs": CS_FACTOR_SPECS,
        "feature_catalog": FEATURE_CATALOG,
        "regime_meta": REGIME_META,
        "default_symbols": {
            "crypto": list(CRYPTO_RICH_UNIVERSE),
            "crypto_broad": list(CRYPTO_BROAD_36_UNIVERSE),
            "tradfi": list(TRADFI_RICH_UNIVERSE),
            "tradfi_50": list(TRADFI_BROAD_50_UNIVERSE),
        },
        "warehouse": get_warehouse_status(db_path=warehouse_path),
        "saved_runs": list_saved_factor_runs(saved_runs_path),
    }


def run_warehouse_sync_service(
    *,
    market: str = "crypto",
    symbols: Sequence[str] | None = None,
    interval: str = "15m",
    target_bars: int = 3000,
    include_derivatives: bool = True,
    warehouse_path: Path = DEFAULT_WAREHOUSE_PATH,
) -> dict[str, Any]:
    res = sync_rich_universe_to_warehouse(
        market=market,
        symbols=symbols,
        interval=interval,
        target_bars=target_bars,
        include_derivatives=include_derivatives,
        db_path=warehouse_path,
    )
    clear_research_result_caches()
    return res


def run_cross_sectional_service(
    *,
    market: str = "crypto",
    symbols: Sequence[str] | None = None,
    interval: str = "15m",
    limit: int = 2000,
    factor_id: str = "csmom_vol_adj",
    forward_horizon: int = 8,
    oos_ratio: float = 0.20,
    fee_bps_one_way: float = 4.0,
    warehouse_path: Path = DEFAULT_WAREHOUSE_PATH,
    panel_override: Mapping[str, Sequence[dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    cache_key: tuple[Any, ...] | None = None
    if panel_override is None:
        sym_key = tuple(sorted(str(s).upper() for s in symbols)) if symbols else None
        cache_key = (
            str(market).lower(),
            sym_key,
            str(interval).lower(),
            int(limit),
            str(factor_id),
            int(forward_horizon),
            round(float(oos_ratio), 4),
            round(float(fee_bps_one_way), 4),
            str(warehouse_path),
        )
        now_t = time.monotonic()
        with _CS_RESULT_CACHE_LOCK:
            hit = _CS_RESULT_CACHE.get(cache_key)
            if hit is not None and (now_t - hit[0]) <= _CS_RESULT_CACHE_TTL_S:
                return copy.deepcopy(hit[1])

    panel, data_meta = resolve_universe_panel(
        market=market,
        symbols=symbols,
        interval=interval,
        limit=limit,
        warehouse_path=warehouse_path,
        panel_override=panel_override,
    )
    res = run_cross_sectional_momentum_analysis(
        panel,
        factor_id=factor_id,
        forward_horizon=forward_horizon,
        interval=interval,
        market=market,
        oos_ratio=oos_ratio,
        fee_bps_one_way=fee_bps_one_way,
    )
    res["data_meta"] = data_meta
    if cache_key is not None and res.get("ok"):
        with _CS_RESULT_CACHE_LOCK:
            if len(_CS_RESULT_CACHE) >= _CS_RESULT_CACHE_MAX:
                oldest = min(_CS_RESULT_CACHE.items(), key=lambda kv: kv[1][0])[0]
                _CS_RESULT_CACHE.pop(oldest, None)
            _CS_RESULT_CACHE[cache_key] = (time.monotonic(), copy.deepcopy(res))
    return res


def run_pure_math_cta_service(
    *,
    market: str = "crypto",
    symbols: Sequence[str] | None = None,
    interval: str = "15m",
    limit: int = 2000,
    top_k: int = 3,
    allow_short: bool = True,
    w_csmom: float = 0.35,
    w_tsmom: float = 0.35,
    w_orderflow: float = 0.20,
    w_oi_fr: float = 0.10,
    w_carry: float = 0.15,
    enable_orthogonal_carry: bool = True,
    corr_cluster_threshold: float = 0.70,
    rebalance_bars: int = 4,
    no_trade_band: float = 0.0,
    mtf_trend_filter: bool = False,
    target_vol_ann: float = 0.22,
    high_vol_scale: float = 0.35,
    taker_fee_bps: float = 5.0,
    slippage_bps: float = 3.0,
    funding_annual_bps: float = 900.0,
    max_dd_halt_pct: float = 15.0,
    oos_ratio: float = 0.20,
    n_trials_dsr: int | None = None,
    warehouse_path: Path = DEFAULT_WAREHOUSE_PATH,
    panel_override: Mapping[str, Sequence[dict[str, Any]]] | None = None,
    rebalance_mode: str = "qp_static",
    trend_response_mode: str = "tanh",
    fast_mode: bool = False,
) -> dict[str, Any]:
    cta_key: tuple[Any, ...] | None = None
    if panel_override is None:
        sym_key = tuple(sorted(str(s).upper() for s in symbols)) if symbols else None
        cta_key = (
            str(market).lower(),
            sym_key,
            str(interval).lower(),
            int(limit),
            int(top_k),
            bool(allow_short),
            round(float(w_csmom), 4),
            round(float(w_tsmom), 4),
            round(float(w_orderflow), 4),
            round(float(w_oi_fr), 4),
            round(float(w_carry), 4),
            bool(enable_orthogonal_carry),
            round(float(corr_cluster_threshold), 4),
            int(rebalance_bars),
            round(float(no_trade_band), 4),
            bool(mtf_trend_filter),
            round(float(target_vol_ann), 4),
            round(float(high_vol_scale), 4),
            round(float(taker_fee_bps), 4),
            round(float(slippage_bps), 4),
            round(float(funding_annual_bps), 4),
            round(float(max_dd_halt_pct), 4),
            round(float(oos_ratio), 4),
            str(rebalance_mode),
            str(trend_response_mode),
            bool(fast_mode),
            str(warehouse_path),
        )
        now_t = time.monotonic()
        with _CTA_RESULT_CACHE_LOCK:
            hit = _CTA_RESULT_CACHE.get(cta_key)
            if hit is not None and (now_t - hit[0]) <= _CTA_RESULT_CACHE_TTL_S:
                return copy.deepcopy(hit[1])

    panel, data_meta = resolve_universe_panel(
        market=market,
        symbols=symbols,
        interval=interval,
        limit=limit,
        warehouse_path=warehouse_path,
        panel_override=panel_override,
    )
    eff_mkt = "tradfi" if str(market).lower().startswith("tradfi") else "crypto"
    pit_wins = None
    if eff_mkt == "crypto":
        try:
            pit_wins = build_pit_active_windows(
                load_pit_contract_snapshots(), include_delisted_registry=True
            )
        except Exception:
            pit_wins = None
    res = run_pure_math_cta_pipeline(
        panel,
        market=eff_mkt,
        interval=interval,
        top_k=top_k,
        allow_short=allow_short,
        w_csmom=w_csmom,
        w_tsmom=w_tsmom,
        w_orderflow=w_orderflow,
        w_oi_fr=w_oi_fr,
        w_carry=w_carry,
        enable_orthogonal_carry=enable_orthogonal_carry,
        corr_cluster_threshold=corr_cluster_threshold,
        rebalance_bars=rebalance_bars,
        no_trade_band=no_trade_band,
        mtf_trend_filter=mtf_trend_filter,
        target_vol_ann=target_vol_ann,
        high_vol_scale=high_vol_scale,
        taker_fee_bps=taker_fee_bps,
        slippage_bps=slippage_bps,
        funding_annual_bps=funding_annual_bps,
        max_dd_halt_pct=max_dd_halt_pct,
        oos_ratio=oos_ratio,
        n_trials_dsr=n_trials_dsr,
        pit_active_windows=pit_wins,
        rebalance_mode=rebalance_mode,
        trend_response_mode=trend_response_mode,
        fast_mode=fast_mode,
    )
    res["data_meta"] = data_meta
    if cta_key is not None and res.get("ok"):
        with _CTA_RESULT_CACHE_LOCK:
            if len(_CTA_RESULT_CACHE) >= _CTA_RESULT_CACHE_MAX:
                oldest = min(_CTA_RESULT_CACHE.items(), key=lambda kv: kv[1][0])[0]
                _CTA_RESULT_CACHE.pop(oldest, None)
            _CTA_RESULT_CACHE[cta_key] = (time.monotonic(), copy.deepcopy(res))
    return res


def run_cross_market_blind_service(
    *,
    source_market: str = "tradfi",
    target_market: str | None = None,
    interval: str = "15m",
    limit: int = 2000,
    recipe: Mapping[str, Any] | None = None,
    warehouse_path: Path = DEFAULT_WAREHOUSE_PATH,
    source_panel_override: Mapping[str, Sequence[dict[str, Any]]] | None = None,
    target_panel_override: Mapping[str, Sequence[dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """跨市场零调参空间盲测服务：源市场冻结参数 -> 对侧陌生市场盲测验真。"""
    src_raw = str(source_market or "tradfi").strip().lower()
    src_mkt = "tradfi" if src_raw.startswith("tradfi") else "crypto"
    if target_market:
        tgt_raw = str(target_market).strip().lower()
        tgt_mkt = "tradfi" if tgt_raw.startswith("tradfi") else "crypto"
    else:
        tgt_mkt = "crypto" if src_mkt == "tradfi" else "tradfi"

    src_panel, src_meta = resolve_universe_panel(
        market=src_raw if src_raw in {"tradfi", "tradfi_50", "crypto"} else src_mkt,
        interval=interval,
        limit=limit,
        warehouse_path=warehouse_path,
        panel_override=source_panel_override,
    )
    tgt_panel, tgt_meta = resolve_universe_panel(
        market=tgt_mkt,
        interval=interval,
        limit=limit,
        warehouse_path=warehouse_path,
        panel_override=target_panel_override,
    )
    res = run_cross_market_blind_validation(
        src_panel,
        tgt_panel,
        source_market=src_mkt,
        target_market=tgt_mkt,
        interval=interval,
        frozen_recipe=recipe,
    )
    res["source_data_meta"] = src_meta
    res["target_data_meta"] = tgt_meta
    return res


def run_llm_diagnose_service(
    snapshot: dict[str, Any],
    *,
    runtime_config_path: Path | None = None,
    secrets_path: Path | None = None,
    use_llm: bool = True,
) -> dict[str, Any]:
    return diagnose_research_snapshot(
        snapshot,
        runtime_config_path=runtime_config_path,
        secrets_path=secrets_path,
        use_llm=use_llm,
    )


def run_features_research_service(
    *,
    market: str = "crypto",
    symbol: str = "BTCUSDT",
    interval: str = "15m",
    venue: str | None = None,
    limit: int = 1500,
    num_bins: int = 28,
    forward_horizon: int = 4,
    embargo_bars: int | None = None,
    candles_override: Sequence[dict[str, Any]] | None = None,
    runtime_config_path: Path | None = None,
    secrets_path: Path | None = None,
    warehouse_path: Path = DEFAULT_WAREHOUSE_PATH,
) -> dict[str, Any]:
    candles, data_meta = resolve_research_candles(
        market=market,
        symbol=symbol,
        interval=interval,
        venue=venue,
        limit=limit,
        candles_override=candles_override,
        runtime_config_path=runtime_config_path,
        secrets_path=secrets_path,
        warehouse_path=warehouse_path,
    )
    vp = compute_extended_volume_profile(candles, num_bins=num_bins)
    tree = run_tree_feature_research(candles, forward_horizon=forward_horizon, embargo_bars=embargo_bars)
    return {
        "ok": bool(vp.get("ok") and tree.get("ok")),
        "data_meta": data_meta,
        "volume_profile": vp,
        "tree_research": tree,
        "disclaimer": "Research outputs are not trading signals",
    }


def run_factor_lab_service(
    *,
    formula: str,
    market: str = "crypto",
    symbol: str = "BTCUSDT",
    interval: str = "15m",
    venue: str | None = None,
    limit: int = 1500,
    forward_horizon: int = 4,
    rolling_window: int = 40,
    quantiles: int = 5,
    candles_override: Sequence[dict[str, Any]] | None = None,
    runtime_config_path: Path | None = None,
    secrets_path: Path | None = None,
    warehouse_path: Path = DEFAULT_WAREHOUSE_PATH,
) -> dict[str, Any]:
    candles, data_meta = resolve_research_candles(
        market=market,
        symbol=symbol,
        interval=interval,
        venue=venue,
        limit=limit,
        candles_override=candles_override,
        runtime_config_path=runtime_config_path,
        secrets_path=secrets_path,
        warehouse_path=warehouse_path,
    )
    res = evaluate_factor_expression(
        candles,
        formula,
        forward_horizon=forward_horizon,
        rolling_window=rolling_window,
        quantiles=quantiles,
        interval=interval,
        market=market,
    )
    res["data_meta"] = data_meta
    return res


def run_factor_library_tree_service(
    *,
    formulas: Sequence[dict[str, str] | str] | None = None,
    market: str = "crypto",
    symbol: str = "BTCUSDT",
    interval: str = "15m",
    limit: int = 1500,
    forward_horizon: int = 4,
    embargo_bars: int | None = None,
    candles_override: Sequence[dict[str, Any]] | None = None,
    runtime_config_path: Path | None = None,
    secrets_path: Path | None = None,
    warehouse_path: Path = DEFAULT_WAREHOUSE_PATH,
) -> dict[str, Any]:
    candles, data_meta = resolve_research_candles(
        market=market,
        symbol=symbol,
        interval=interval,
        limit=limit,
        candles_override=candles_override,
        runtime_config_path=runtime_config_path,
        secrets_path=secrets_path,
        warehouse_path=warehouse_path,
    )
    res = evaluate_factor_library_with_tree(
        candles,
        formulas=formulas,
        forward_horizon=forward_horizon,
        embargo_bars=embargo_bars,
    )
    res["data_meta"] = data_meta
    return res


def run_footprint_service(
    *,
    symbol: str = "BTCUSDT",
    limit: int = 3000,
    num_bars: int = 16,
    force_fetch: bool = False,
    warehouse_path: Path = DEFAULT_WAREHOUSE_PATH,
) -> dict[str, Any]:
    return run_footprint_analysis_service(
        symbol=symbol,
        limit=limit,
        num_bars=num_bars,
        force_fetch=force_fetch,
        db_path=warehouse_path,
    )


def run_factor_correlation_service(
    *,
    formulas: Sequence[dict[str, str] | str],
    market: str = "crypto",
    symbol: str = "BTCUSDT",
    interval: str = "15m",
    venue: str | None = None,
    limit: int = 1500,
    redundancy_threshold: float = 0.70,
    candles_override: Sequence[dict[str, Any]] | None = None,
    runtime_config_path: Path | None = None,
    secrets_path: Path | None = None,
    warehouse_path: Path = DEFAULT_WAREHOUSE_PATH,
) -> dict[str, Any]:
    candles, data_meta = resolve_research_candles(
        market=market,
        symbol=symbol,
        interval=interval,
        venue=venue,
        limit=limit,
        candles_override=candles_override,
        runtime_config_path=runtime_config_path,
        secrets_path=secrets_path,
        warehouse_path=warehouse_path,
    )
    res = compute_factor_correlation_matrix(candles, formulas, redundancy_threshold=redundancy_threshold)
    res["data_meta"] = data_meta
    return res


def run_regime_analysis_service(
    *,
    market: str = "crypto",
    symbol: str = "BTCUSDT",
    interval: str = "15m",
    venue: str | None = None,
    limit: int = 1500,
    formula: str | None = None,
    candles_override: Sequence[dict[str, Any]] | None = None,
    runtime_config_path: Path | None = None,
    secrets_path: Path | None = None,
    warehouse_path: Path = DEFAULT_WAREHOUSE_PATH,
) -> dict[str, Any]:
    candles, data_meta = resolve_research_candles(
        market=market,
        symbol=symbol,
        interval=interval,
        venue=venue,
        limit=limit,
        candles_override=candles_override,
        runtime_config_path=runtime_config_path,
        secrets_path=secrets_path,
        warehouse_path=warehouse_path,
    )
    # 用副本避免把 data_meta/candles 等请求级字段写进缓存；统一使用严格因果 HMM 对齐 buy_hold_breakdown 与 strategy_breakdown
    n_c = len(candles)
    hmm_kwargs: dict[str, Any] = {"causal_only": True}
    if n_c > 24:
        hmm_kwargs["train_end"] = max(24, min(n_c - 1, int(n_c * 0.80)))
    hmm = copy.deepcopy(_fit_hmm_cached(candles, interval=interval, market=market, **hmm_kwargs))
    if not hmm.get("ok"):
        hmm["data_meta"] = data_meta
        return hmm

    closes = np.array([max(float(c.get("c") or 0.0), 1e-12) for c in candles], dtype=np.float64)
    bh_ret = np.zeros(len(candles), dtype=np.float64)
    bh_ret[1:] = (closes[1:] - closes[:-1]) / closes[:-1]
    bh_breakdown = decompose_strategy_by_regime(bh_ret, hmm["regimes"], interval=interval, market=market)

    strategy_breakdown: list[dict[str, Any]] = []
    if formula:
        sim_res = run_two_stage_simulation(
            candles,
            formula=formula,
            interval=interval,
            market=market,
            precomputed_hmm=hmm,
        )
        if sim_res.get("ok"):
            strategy_breakdown = sim_res["stage_b_simulation"]["regime_breakdown"]

    # 抽样保留最多 600 根绘制大样本 HMM K 线避免前端过载
    stride = max(1, int(math.ceil(len(candles) / 600)))
    chart_candles = [
        {"t": int(c["t"]), "o": c["o"], "h": c["h"], "l": c["l"], "c": c["c"], "v": c.get("v", 0)}
        for c in candles[::stride]
    ]
    hmm["data_meta"] = data_meta
    hmm["candles"] = chart_candles
    hmm["chart_stride"] = stride
    hmm["buy_hold_breakdown"] = bh_breakdown
    hmm["strategy_breakdown"] = strategy_breakdown
    return hmm


def run_two_stage_simulation_service(
    *,
    formula: str,
    market: str = "crypto",
    symbol: str = "BTCUSDT",
    interval: str = "15m",
    venue: str | None = None,
    limit: int = 1500,
    start_date: str | int | float | None = None,
    end_date: str | int | float | None = None,
    entry_z: float = 0.85,
    exit_z: float = 0.15,
    allow_short: bool = True,
    signal_direction: int = 1,
    taker_fee_bps: float | None = None,
    maker_fee_bps: float | None = None,
    base_spread_bps: float | None = None,
    impact_coeff: float | None = None,
    queue_fill_prob: float = 0.72,
    funding_annual_bps: float | None = None,
    target_vol_ann: float = 0.25,
    high_vol_scale: float = 0.35,
    max_dd_halt_pct: float = 12.0,
    n_trials_audit: int = 15,
    min_hold_bars: int = 0,
    candles_override: Sequence[dict[str, Any]] | None = None,
    runtime_config_path: Path | None = None,
    secrets_path: Path | None = None,
    warehouse_path: Path = DEFAULT_WAREHOUSE_PATH,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    s_ts = _parse_date_bound(start_date, is_end=False)
    e_ts = _parse_date_bound(end_date, is_end=True)
    if s_ts is not None and e_ts is not None and s_ts > e_ts:
        return {"ok": False, "error": f"回测起始日期 ({start_date}) 不能晚于结束日期 ({end_date})"}

    candles, data_meta = resolve_research_candles(
        market=market,
        symbol=symbol,
        interval=interval,
        venue=venue,
        limit=limit,
        start_date=start_date,
        end_date=end_date,
        candles_override=candles_override,
        runtime_config_path=runtime_config_path,
        secrets_path=secrets_path,
        warehouse_path=warehouse_path,
    )
    if len(candles) < 60:
        avail = data_meta.get("available_range") or {}
        avail_hint = (
            f"（本地仓可用日期：{avail['min_date']} ~ {avail['max_date']}，共 {avail['total_bars']} 根）"
            if avail.get("available")
            else ""
        )
        return {
            "ok": False,
            "error": f"选定回测区间仅 {len(candles)} 根 K 线，至少需要 60 根{avail_hint}",
            "data_meta": data_meta,
        }

    # 极速三级缓存复用：K线切片缓存 + 微结构特征缓存 + 严格因果 HMM 缓存
    extracted, feat_hit = _extract_features_cached(candles)
    oos_split = max(36, int(len(candles) * 0.80))
    hmm_res, hmm_hit = _fit_hmm_cached_with_status(
        candles,
        interval=interval,
        market=market,
        train_end=oos_split,
        causal_only=True,
    )
    res = run_two_stage_simulation(
        candles,
        formula=formula,
        interval=interval,
        market=market,
        entry_z=entry_z,
        exit_z=exit_z,
        allow_short=allow_short,
        signal_direction=signal_direction,
        taker_fee_bps=taker_fee_bps,
        maker_fee_bps=maker_fee_bps,
        base_spread_bps=base_spread_bps,
        impact_coeff=impact_coeff,
        queue_fill_prob=queue_fill_prob,
        funding_annual_bps=funding_annual_bps,
        target_vol_ann=target_vol_ann,
        high_vol_scale=high_vol_scale,
        max_dd_halt_pct=max_dd_halt_pct,
        n_trials_audit=n_trials_audit,
        min_hold_bars=min_hold_bars,
        precomputed_extracted=extracted,
        precomputed_hmm=hmm_res if hmm_res.get("ok") else None,
    )
    total_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    res["data_meta"] = data_meta
    res["perf"] = {
        "total_ms": total_ms,
        "compute_ms": float(res.get("compute_ms") or total_ms),
        "candle_cache_hit": bool(data_meta.get("candle_cache_hit", False)),
        "feature_cache_hit": bool(feat_hit),
        "hmm_cache_hit": bool(hmm_hit),
    }
    return res
