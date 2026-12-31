"""PrismQuant Research OS 2.0 — 统一富数据加载（优先 DuckDB 深度仓）、截面/动量、纯数学 CTA 与 LLM 审稿编排层。"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import os
import tempfile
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
    CAUSAL_HMM_VERSION,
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
_CS_RESULT_CACHE_TTL_S = 180.0
_CS_RESULT_CACHE_MAX = 24

_CTA_RESULT_CACHE: dict[tuple[Any, ...], tuple[float, dict[str, Any]]] = {}
_CTA_RESULT_CACHE_LOCK = threading.Lock()
_CTA_RESULT_CACHE_TTL_S = 180.0
_CTA_RESULT_CACHE_MAX = 24

_INFLIGHT_LOCK = threading.Lock()
_INFLIGHT_EVENTS: dict[str, threading.Event] = {}

_GENERIC_RESULT_CACHE: dict[tuple[Any, ...], tuple[float, dict[str, Any]]] = {}
_GENERIC_RESULT_CACHE_LOCK = threading.Lock()
_GENERIC_RESULT_CACHE_TTL_S = 180.0
_GENERIC_RESULT_CACHE_MAX = 64


_DISK_CACHE_TTL_S = 86400.0
_TRACKED_CACHE_DIRS_LOCK = threading.Lock()
_TRACKED_CACHE_DIRS: set[Path] = set()
_CACHE_META_KEY = "__pq_cache_meta__"


def _warehouse_fingerprint(warehouse_path: Path) -> tuple[str, int, int]:
    """返回规范化仓库路径与 DuckDB 文件指纹 (resolved_path, mtime_ns, size)；不存在则为 (resolved_path, 0, 0)。"""
    resolved = Path(warehouse_path).resolve()
    resolved_str = str(resolved)
    try:
        if resolved.is_file():
            st = resolved.stat()
            return resolved_str, int(st.st_mtime_ns), int(st.st_size)
    except OSError:
        pass
    return resolved_str, 0, 0


def _warehouse_generation(stamp: tuple[str, int, int]) -> tuple[int, int, int] | None:
    """主文件被替换、写前日志未合并或状态不可验证时，不得沿用旧研究结果。"""
    path, mtime, size = stamp
    if mtime <= 0 or size <= 0:
        return None
    try:
        os.stat(path + ".wal")
    except FileNotFoundError:
        try:
            info = os.stat(path)
        except OSError:
            return None
        if (info.st_mtime_ns, info.st_size) == (mtime, size):
            return info.st_dev, info.st_ino, info.st_ctime_ns
    except OSError:
        return None
    return None


def _track_cache_dir(cache_dir: Path) -> None:
    try:
        resolved_dir = Path(cache_dir).resolve()
    except OSError:
        resolved_dir = Path(cache_dir)
    with _TRACKED_CACHE_DIRS_LOCK:
        _TRACKED_CACHE_DIRS.add(resolved_dir)


def _disk_cache_path(kind: str, cache_key: tuple[Any, ...], warehouse_path: Path) -> Path:
    resolved_wh = Path(warehouse_path).resolve()
    cache_dir = resolved_wh.parent / "research_cache"
    _track_cache_dir(cache_dir)
    sig = hashlib.sha256(repr((kind, str(resolved_wh), cache_key)).encode("utf-8")).hexdigest()[:24]
    return cache_dir / f"{kind}_{sig}.json"


def _read_disk_cache(
    path: Path,
    *,
    expected_fingerprint: tuple[str, int, int] | None = None,
) -> dict[str, Any] | None:
    try:
        if not path.is_file():
            return None
        age = time.time() - path.stat().st_mtime
        if age > _DISK_CACHE_TTL_S:
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or not data.get("ok"):
            return None
        meta = data.pop(_CACHE_META_KEY, None)
        if expected_fingerprint is not None:
            if not isinstance(meta, dict):
                return None
            if (
                str(meta.get("wh") or "") != expected_fingerprint[0]
                or int(meta.get("mtime_ns", -1)) != expected_fingerprint[1]
                or int(meta.get("size", -1)) != expected_fingerprint[2]
            ):
                return None
        return data
    except Exception:
        return None


def _write_disk_cache(
    path: Path,
    payload: dict[str, Any],
    *,
    wh_fingerprint: tuple[str, int, int] | None = None,
) -> None:
    tmp_path: str | None = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        _track_cache_dir(path.parent)
        to_write = dict(payload)
        if wh_fingerprint is not None:
            to_write[_CACHE_META_KEY] = {
                "wh": wh_fingerprint[0],
                "mtime_ns": int(wh_fingerprint[1]),
                "size": int(wh_fingerprint[2]),
            }
        serialized = json.dumps(to_write, ensure_ascii=False)
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.stem}.",
            suffix=".tmp",
            delete=False,
        ) as tf:
            tmp_path = tf.name
            tf.write(serialized)
            tf.flush()
        os.replace(tmp_path, path)
        tmp_path = None
    except Exception:
        pass
    finally:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def _evict_oldest_if_full(cache: dict[Any, tuple[Any, ...]], max_size: int) -> None:
    while len(cache) >= max_size:
        oldest = min(cache.items(), key=lambda kv: kv[1][0])[0]
        cache.pop(oldest, None)


def clear_research_result_caches(warehouse_path: Path | None = None) -> None:
    """数据仓库更新后立即清空进程内 L1 缓存与对应仓库（或全部已追踪仓库）的 L2 磁盘研究缓存。"""
    with _CS_RESULT_CACHE_LOCK:
        _CS_RESULT_CACHE.clear()
    with _CTA_RESULT_CACHE_LOCK:
        _CTA_RESULT_CACHE.clear()
    with _GENERIC_RESULT_CACHE_LOCK:
        _GENERIC_RESULT_CACHE.clear()
    with _CANDLE_SLICE_CACHE_LOCK:
        _CANDLE_SLICE_CACHE.clear()
    with _HMM_CACHE_LOCK:
        _HMM_CACHE.clear()
    with _FEATURES_CACHE_LOCK:
        _FEATURES_CACHE.clear()
    target_dirs: set[Path] = set()
    if warehouse_path is not None:
        target_dirs.add(Path(warehouse_path).resolve().parent / "research_cache")
    else:
        target_dirs.add(DEFAULT_WAREHOUSE_PATH.resolve().parent / "research_cache")
        with _TRACKED_CACHE_DIRS_LOCK:
            target_dirs.update(_TRACKED_CACHE_DIRS)
    for cdir in target_dirs:
        try:
            if cdir.is_dir():
                for p in cdir.glob("*.json"):
                    try:
                        p.unlink()
                    except Exception:
                        pass
        except Exception:
            pass


def _run_cached_research_op(
    kind: str,
    cache_key: tuple[Any, ...],
    warehouse_path: Path,
    compute_fn: Any,
    *,
    refresh_fingerprint_after_compute: bool = False,
) -> dict[str, Any]:
    """统一 L1 内存 + L2 磁盘持久化（含仓库路径与 DuckDB 文件指纹校验）+ 循环重竞争单飞锁封装。"""
    wh_fp = _warehouse_fingerprint(warehouse_path)
    resolved_wh, mtime_ns, size = wh_fp
    if kind in {"fac", "reg", "sim"}:
        generation = _warehouse_generation(wh_fp)
        if generation is None:
            return compute_fn()
        cache_key = (CAUSAL_HMM_VERSION, generation, *cache_key)
    mem_key = (kind, resolved_wh, (mtime_ns, size), cache_key)
    disk_path = _disk_cache_path(kind, cache_key, warehouse_path)
    inflight_key = f"{kind}:{resolved_wh}:{mtime_ns}:{size}:{repr(cache_key)}"

    own_ev: threading.Event | None = None
    max_wait_rounds = 4
    for _round in range(max_wait_rounds):
        now = time.monotonic()
        with _GENERIC_RESULT_CACHE_LOCK:
            hit = _GENERIC_RESULT_CACHE.get(mem_key)
            if hit is not None and (now - hit[0]) <= _GENERIC_RESULT_CACHE_TTL_S:
                return copy.deepcopy(hit[1])

        disk_hit = _read_disk_cache(disk_path, expected_fingerprint=wh_fp)
        if disk_hit is not None:
            with _GENERIC_RESULT_CACHE_LOCK:
                _evict_oldest_if_full(_GENERIC_RESULT_CACHE, _GENERIC_RESULT_CACHE_MAX)
                _GENERIC_RESULT_CACHE[mem_key] = (time.monotonic(), copy.deepcopy(disk_hit))
            return copy.deepcopy(disk_hit)

        wait_ev: threading.Event | None = None
        with _INFLIGHT_LOCK:
            existing = _INFLIGHT_EVENTS.get(inflight_key)
            if existing is not None:
                wait_ev = existing
            else:
                own_ev = threading.Event()
                _INFLIGHT_EVENTS[inflight_key] = own_ev
                break

        if wait_ev is not None:
            signaled = wait_ev.wait(timeout=90.0)
            if not signaled:
                # 超时后再尝试一次缓存读取；仍未命中则在下一轮重竞争或直接回退计算，避免无限阻塞
                with _GENERIC_RESULT_CACHE_LOCK:
                    hit_t = _GENERIC_RESULT_CACHE.get(mem_key)
                    if hit_t is not None and (time.monotonic() - hit_t[0]) <= _GENERIC_RESULT_CACHE_TTL_S:
                        return copy.deepcopy(hit_t[1])
                disk_t = _read_disk_cache(disk_path, expected_fingerprint=wh_fp)
                if disk_t is not None:
                    with _GENERIC_RESULT_CACHE_LOCK:
                        _evict_oldest_if_full(_GENERIC_RESULT_CACHE, _GENERIC_RESULT_CACHE_MAX)
                        _GENERIC_RESULT_CACHE[mem_key] = (time.monotonic(), copy.deepcopy(disk_t))
                    return copy.deepcopy(disk_t)
                break

    # 若历经等待循环仍未抢到 leader，最后一次尝试抢注 leader，确保不会出现惊群
    if own_ev is None:
        with _INFLIGHT_LOCK:
            existing = _INFLIGHT_EVENTS.get(inflight_key)
            if existing is None:
                own_ev = threading.Event()
                _INFLIGHT_EVENTS[inflight_key] = own_ev

    try:
        res = compute_fn()
        if isinstance(res, dict) and res.get("ok"):
            store_fp = _warehouse_fingerprint(warehouse_path) if refresh_fingerprint_after_compute else wh_fp
            store_mem_key = (kind, store_fp[0], (store_fp[1], store_fp[2]), cache_key)
            with _GENERIC_RESULT_CACHE_LOCK:
                _evict_oldest_if_full(_GENERIC_RESULT_CACHE, _GENERIC_RESULT_CACHE_MAX)
                _GENERIC_RESULT_CACHE[store_mem_key] = (time.monotonic(), copy.deepcopy(res))
            _write_disk_cache(disk_path, res, wh_fingerprint=store_fp)
        return res
    finally:
        if own_ev is not None:
            with _INFLIGHT_LOCK:
                if _INFLIGHT_EVENTS.get(inflight_key) is own_ev:
                    _INFLIGHT_EVENTS.pop(inflight_key, None)
            own_ev.set()


def _candles_fingerprint(candles: Sequence[Mapping[str, Any]]) -> str | None:
    """完整纳入每根行情及衍生字段，无法无损序列化时不复用。"""
    try:
        raw = json.dumps(candles, allow_nan=False, sort_keys=True, separators=(",", ":"))
    except (ValueError, TypeError, OverflowError, RecursionError):
        return None
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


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
    n_iter: int = 24,
    smooth_min_run: int = 3,
) -> tuple[Any, ...] | None:
    evidence = _candles_fingerprint(candles)
    if evidence is None:
        return None
    return (
        CAUSAL_HMM_VERSION,
        str(interval),
        canonicalize_market(market),
        len(candles),
        train_end,
        bool(causal_only),
        n_iter,
        smooth_min_run,
        evidence,
    )


def _copy_hmm_result(result: dict[str, Any]) -> dict[str, Any]:
    """逐根概率与区间只含标量，按行复制；其余嵌套结果仍深拷贝。"""
    rest = result.copy()
    rows = {k: [row.copy() for row in rest.pop(k)] for k in ("posteriors", "segments") if k in rest}
    return {**copy.deepcopy(rest), **rows}


def _fit_hmm_cached_with_status(
    candles: Sequence[Mapping[str, Any]],
    *,
    interval: str = "15m",
    market: str = "crypto",
    **kwargs: Any,
) -> tuple[dict[str, Any], bool]:
    """按完整行情、市场、训练切点和拟合参数缓存，返回值与缓存隔离。"""
    if len(candles) < 28:
        return {"ok": False}, False
    canon_mkt = canonicalize_market(market)
    key = _hmm_cache_key(
        candles,
        interval,
        market=canon_mkt,
        **kwargs,
    )
    now = time.monotonic()
    if key is not None:
        with _HMM_CACHE_LOCK:
            hit = _HMM_CACHE.get(key)
        if hit is not None and (now - hit[0]) <= _HMM_CACHE_TTL_S:
            return _copy_hmm_result(hit[1]), True
    res = fit_hmm_regimes(candles, interval=interval, market=canon_mkt, **kwargs)
    if key is not None and res.get("ok"):
        with _HMM_CACHE_LOCK:
            _HMM_CACHE[key] = (now, res)
            if len(_HMM_CACHE) > _HMM_CACHE_MAX:
                for stale in list(_HMM_CACHE)[: len(_HMM_CACHE) - _HMM_CACHE_MAX]:
                    _HMM_CACHE.pop(stale, None)
    return _copy_hmm_result(res), False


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
    evidence = _candles_fingerprint(candles)
    if evidence is None:
        return extract_microstructure_features(candles), False
    key = (len(candles), evidence)
    now = time.monotonic()
    with _FEATURES_CACHE_LOCK:
        hit = _FEATURES_CACHE.get(key)
        if hit is not None and (now - hit[0]) <= _FEATURES_CACHE_TTL_S:
            return copy.deepcopy(hit[1]), True
    extracted = extract_microstructure_features(candles)
    with _FEATURES_CACHE_LOCK:
        _FEATURES_CACHE[key] = (now, copy.deepcopy(extracted))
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

    # 先核对仓库及未合并日志，再考虑切片复用。
    wh_fp = _warehouse_fingerprint(warehouse_path)
    db_mtime = wh_fp[1]
    generation = _warehouse_generation(wh_fp)
    slice_key = (*wh_fp, generation, str(market).lower(), str(symbol).upper(), str(interval).lower(), lim, s_ts, e_ts)
    if generation is not None:
        now_m = time.monotonic()
        with _CANDLE_SLICE_CACHE_LOCK:
            hit_c = _CANDLE_SLICE_CACHE.get(slice_key)
            if hit_c is not None and (now_m - hit_c[0]) <= _CANDLE_SLICE_CACHE_TTL_S:
                meta_copy = copy.deepcopy(hit_c[2])
                meta_copy["candle_cache_hit"] = True
                return copy.deepcopy(hit_c[1]), meta_copy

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
        if generation is not None:
            with _CANDLE_SLICE_CACHE_LOCK:
                _CANDLE_SLICE_CACHE[slice_key] = (time.monotonic(), copy.deepcopy(wh_bars), copy.deepcopy(meta))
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
    as_of_ts: int | None = None,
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
    batch = load_rich_bars_many(mkt, sym_list, interval, limit=limit, db_path=warehouse_path,
                                **({"as_of_ts": as_of_ts} if as_of_ts is not None else {}))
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
    clear_research_result_caches(warehouse_path)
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
    disk_path: Path | None = None
    flight_key: str | None = None
    my_event: threading.Event | None = None
    wh_fp = _warehouse_fingerprint(warehouse_path) if panel_override is None else None
    if wh_fp is not None and (generation := _warehouse_generation(wh_fp)) is not None:
        resolved_wh, mtime_ns, size = wh_fp
        sym_key = tuple(str(s).upper() for s in symbols) if symbols else None
        base_key = (
            CAUSAL_HMM_VERSION, generation,
            str(market).lower(),
            sym_key,
            str(interval).lower(),
            int(limit),
            str(factor_id),
            int(forward_horizon),
            float(oos_ratio),
            float(fee_bps_one_way),
            resolved_wh,
        )
        cache_key = (*base_key, (mtime_ns, size))
        disk_path = _disk_cache_path("cs", base_key, warehouse_path)
        flight_key = f"cs:{resolved_wh}:{mtime_ns}:{size}:{disk_path.name}"

        for _attempt in range(4):
            now_t = time.monotonic()
            with _CS_RESULT_CACHE_LOCK:
                hit = _CS_RESULT_CACHE.get(cache_key)
                if hit is not None and (now_t - hit[0]) <= _CS_RESULT_CACHE_TTL_S:
                    return copy.deepcopy(hit[1])
            disk_hit = _read_disk_cache(disk_path, expected_fingerprint=wh_fp)
            if disk_hit is not None:
                with _CS_RESULT_CACHE_LOCK:
                    _evict_oldest_if_full(_CS_RESULT_CACHE, _CS_RESULT_CACHE_MAX)
                    _CS_RESULT_CACHE[cache_key] = (time.monotonic(), copy.deepcopy(disk_hit))
                return copy.deepcopy(disk_hit)

            # 单飞循环重竞争：若另一线程正在算同一参数，等待其算完直接复用；leader 失败时仅一个 waiter 重竞争接棒
            wait_evt: threading.Event | None = None
            with _INFLIGHT_LOCK:
                existing = _INFLIGHT_EVENTS.get(flight_key)
                if existing is not None:
                    wait_evt = existing
                else:
                    my_event = threading.Event()
                    _INFLIGHT_EVENTS[flight_key] = my_event
                    break
            if wait_evt is not None:
                signaled = wait_evt.wait(timeout=90.0)
                if not signaled:
                    break
                continue

        if my_event is None and flight_key is not None:
            with _INFLIGHT_LOCK:
                if _INFLIGHT_EVENTS.get(flight_key) is None:
                    my_event = threading.Event()
                    _INFLIGHT_EVENTS[flight_key] = my_event

    try:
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
                _evict_oldest_if_full(_CS_RESULT_CACHE, _CS_RESULT_CACHE_MAX)
                _CS_RESULT_CACHE[cache_key] = (time.monotonic(), copy.deepcopy(res))
            if disk_path is not None:
                _write_disk_cache(disk_path, res, wh_fingerprint=wh_fp)
        return res
    finally:
        if my_event is not None and flight_key is not None:
            with _INFLIGHT_LOCK:
                if _INFLIGHT_EVENTS.get(flight_key) is my_event:
                    _INFLIGHT_EVENTS.pop(flight_key, None)
            my_event.set()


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
    cta_disk: Path | None = None
    flight_key: str | None = None
    my_event: threading.Event | None = None
    wh_fp = _warehouse_fingerprint(warehouse_path) if panel_override is None else None
    eff_mkt = "tradfi" if str(market).lower().startswith("tradfi") else "crypto"
    pit_wins = None
    if eff_mkt == "crypto":
        try:
            pit_wins = build_pit_active_windows(
                load_pit_contract_snapshots(), include_delisted_registry=True
            )
        except Exception:
            wh_fp = None

    if wh_fp is not None and (generation := _warehouse_generation(wh_fp)) is not None:
        resolved_wh, mtime_ns, size = wh_fp
        sym_key = tuple(str(s).upper() for s in symbols) if symbols else None
        dsr_key = int(n_trials_dsr) if n_trials_dsr is not None else None
        base_cta_key = (
            CAUSAL_HMM_VERSION, generation, tuple(sorted((pit_wins or {}).items())),
            str(market).lower(),
            sym_key,
            str(interval).lower(),
            int(limit),
            int(top_k),
            bool(allow_short),
            float(w_csmom),
            float(w_tsmom),
            float(w_orderflow),
            float(w_oi_fr),
            float(w_carry),
            bool(enable_orthogonal_carry),
            float(corr_cluster_threshold),
            int(rebalance_bars),
            float(no_trade_band),
            bool(mtf_trend_filter),
            float(target_vol_ann),
            float(high_vol_scale),
            float(taker_fee_bps),
            float(slippage_bps),
            float(funding_annual_bps),
            float(max_dd_halt_pct),
            float(oos_ratio),
            dsr_key,
            str(rebalance_mode),
            str(trend_response_mode),
            bool(fast_mode),
            resolved_wh,
        )
        cta_key = (*base_cta_key, (mtime_ns, size))
        cta_disk = _disk_cache_path("cta", base_cta_key, warehouse_path)
        flight_key = f"cta:{resolved_wh}:{mtime_ns}:{size}:{cta_disk.name}"

        for _attempt in range(4):
            now_t = time.monotonic()
            with _CTA_RESULT_CACHE_LOCK:
                hit = _CTA_RESULT_CACHE.get(cta_key)
                if hit is not None and (now_t - hit[0]) <= _CTA_RESULT_CACHE_TTL_S:
                    return copy.deepcopy(hit[1])
            disk_hit = _read_disk_cache(cta_disk, expected_fingerprint=wh_fp)
            if disk_hit is not None:
                with _CTA_RESULT_CACHE_LOCK:
                    _evict_oldest_if_full(_CTA_RESULT_CACHE, _CTA_RESULT_CACHE_MAX)
                    _CTA_RESULT_CACHE[cta_key] = (time.monotonic(), copy.deepcopy(disk_hit))
                return copy.deepcopy(disk_hit)

            wait_evt: threading.Event | None = None
            with _INFLIGHT_LOCK:
                existing = _INFLIGHT_EVENTS.get(flight_key)
                if existing is not None:
                    wait_evt = existing
                else:
                    my_event = threading.Event()
                    _INFLIGHT_EVENTS[flight_key] = my_event
                    break
            if wait_evt is not None:
                signaled = wait_evt.wait(timeout=90.0)
                if not signaled:
                    break
                continue

        if my_event is None and flight_key is not None:
            with _INFLIGHT_LOCK:
                if _INFLIGHT_EVENTS.get(flight_key) is None:
                    my_event = threading.Event()
                    _INFLIGHT_EVENTS[flight_key] = my_event

    try:
        panel, data_meta = resolve_universe_panel(
            market=market,
            symbols=symbols,
            interval=interval,
            limit=limit,
            warehouse_path=warehouse_path,
            panel_override=panel_override,
        )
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
                _evict_oldest_if_full(_CTA_RESULT_CACHE, _CTA_RESULT_CACHE_MAX)
                _CTA_RESULT_CACHE[cta_key] = (time.monotonic(), copy.deepcopy(res))
            if cta_disk is not None:
                _write_disk_cache(cta_disk, res, wh_fingerprint=wh_fp)
        return res
    finally:
        if my_event is not None and flight_key is not None:
            with _INFLIGHT_LOCK:
                if _INFLIGHT_EVENTS.get(flight_key) is my_event:
                    _INFLIGHT_EVENTS.pop(flight_key, None)
            my_event.set()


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
    def _compute() -> dict[str, Any]:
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

    if candles_override is not None:
        return _compute()
    ck = (str(market), str(symbol).upper(), str(interval), str(venue or ""), int(limit), int(num_bins), int(forward_horizon), embargo_bars)
    return _run_cached_research_op("feat", ck, warehouse_path, _compute)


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
    def _compute() -> dict[str, Any]:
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

    if candles_override is not None:
        return _compute()
    ck = (str(formula).strip(), str(market), str(symbol).upper(), str(interval), str(venue or ""), int(limit), int(forward_horizon), int(rolling_window), int(quantiles))
    return _run_cached_research_op("fac", ck, warehouse_path, _compute)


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
    venue: str | None = None,
    product_type: str | None = None,
    runtime_config_path: Path | None = None,
) -> dict[str, Any]:
    from quant_system.research_os.footprint_engine import current_footprint, footprint_scope

    symbol = str(symbol).strip().upper()
    scope = footprint_scope(symbol, venue, product_type, runtime_config_path)
    if scope is None:
        return {"ok": False, "error": "足迹渠道或产品与标的不符"}

    def _compute() -> dict[str, Any]:
        result = run_footprint_analysis_service(
            symbol=symbol,
            limit=limit,
            num_bars=num_bars,
            force_fetch=force_fetch,
            db_path=warehouse_path,
            preferred_venue=scope[0],
            product_type=scope[1],
        )
        if result.get("ok") and not current_footprint(result, symbol, scope):
            return {"ok": False, "error": "足迹来源或时间无法核实"}
        return result

    ck = (symbol, int(limit), int(num_bars), *scope)
    if not force_fetch:
        cached = _run_cached_research_op("fp", ck, warehouse_path, _compute, refresh_fingerprint_after_compute=True)
        if not cached.get("ok") or current_footprint(cached, symbol, scope):
            return cached
    res = _compute()
    if res.get("ok") and current_footprint(res, symbol, scope):
        post_fp = _warehouse_fingerprint(warehouse_path)
        mem_key = ("fp", post_fp[0], (post_fp[1], post_fp[2]), ck)
        disk_path = _disk_cache_path("fp", ck, warehouse_path)
        with _GENERIC_RESULT_CACHE_LOCK:
            _evict_oldest_if_full(_GENERIC_RESULT_CACHE, _GENERIC_RESULT_CACHE_MAX)
            _GENERIC_RESULT_CACHE[mem_key] = (time.monotonic(), copy.deepcopy(res))
        _write_disk_cache(disk_path, res, wh_fingerprint=post_fp)
    return res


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
    def _compute() -> dict[str, Any]:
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
        n_c = len(candles)
        hmm_kwargs: dict[str, Any] = {"causal_only": True}
        if n_c > 24:
            hmm_kwargs["train_end"] = max(24, min(n_c - 1, int(n_c * 0.80)))
        hmm = _fit_hmm_cached(candles, interval=interval, market=market, **hmm_kwargs)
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

        stride = max(1, int(math.ceil(len(candles) / 600)))
        indices = list(range(0, len(candles), stride))
        if indices and indices[-1] != len(candles) - 1:
            indices.append(len(candles) - 1)
        chart_candles = [
            {"t": int(c["t"]), "o": c["o"], "h": c["h"], "l": c["l"], "c": c["c"], "v": c.get("v", 0)}
            for c in (candles[i] for i in indices)
        ]
        hmm["data_meta"] = data_meta
        hmm["candles"] = chart_candles
        hmm["chart_stride"] = stride
        hmm["chart_indices"] = indices
        hmm["buy_hold_breakdown"] = bh_breakdown
        hmm["strategy_breakdown"] = strategy_breakdown
        return hmm

    if candles_override is not None:
        return _compute()
    ck = (str(market), str(symbol).upper(), str(interval), str(venue or ""), int(limit), str(formula or "").strip())
    return _run_cached_research_op("reg", ck, warehouse_path, _compute)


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
    s_ts = _parse_date_bound(start_date, is_end=False)
    e_ts = _parse_date_bound(end_date, is_end=True)
    if s_ts is not None and e_ts is not None and s_ts > e_ts:
        return {"ok": False, "error": f"回测起始日期 ({start_date}) 不能晚于结束日期 ({end_date})"}

    def _compute() -> dict[str, Any]:
        t0 = time.perf_counter()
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

    if candles_override is not None:
        return _compute()
    ck = (
        str(formula).strip(),
        str(market),
        str(symbol).upper(),
        str(interval),
        str(venue or ""),
        int(limit),
        s_ts,
        e_ts,
        float(entry_z),
        float(exit_z),
        bool(allow_short),
        int(signal_direction),
        taker_fee_bps,
        maker_fee_bps,
        base_spread_bps,
        impact_coeff,
        float(queue_fill_prob),
        funding_annual_bps,
        float(target_vol_ann),
        float(high_vol_scale),
        float(max_dd_halt_pct),
        int(n_trials_audit),
        int(min_hold_bars),
    )
    return _run_cached_research_op("sim", ck, warehouse_path, _compute)
