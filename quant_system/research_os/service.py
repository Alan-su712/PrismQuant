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

from quant_system.dashboard.kline_service import fetch_market_klines
from quant_system.research_os.cross_sectional import CS_FACTOR_SPECS, run_cross_sectional_momentum_analysis
from quant_system.research_os.cta_engine import run_pure_math_cta_pipeline
from quant_system.research_os.data_warehouse import (
    CRYPTO_RICH_UNIVERSE,
    DEFAULT_WAREHOUSE_PATH,
    TRADFI_BROAD_50_UNIVERSE,
    TRADFI_RICH_UNIVERSE,
    assess_data_richness,
    generate_correlated_universe_benchmark,
    get_warehouse_status,
    load_rich_bars_from_warehouse,
    load_rich_bars_many,
    maintain_warehouse,
    sync_rich_universe_to_warehouse,
)
from quant_system.research_os.factor_lab import (
    PRESET_FACTORS,
    SAVED_RUNS_PATH,
    compute_factor_correlation_matrix,
    delete_saved_factor_run,
    evaluate_factor_expression,
    evaluate_factor_library_with_tree,
    list_saved_factor_runs,
    save_factor_run,
)
from quant_system.research_os.footprint_engine import run_footprint_analysis_service
from quant_system.research_os.hmm_regime import REGIME_META, decompose_strategy_by_regime, fit_hmm_regimes
from quant_system.research_os.llm_analyst import diagnose_research_snapshot
from quant_system.research_os.orderflow_features import (
    FEATURE_CATALOG,
    compute_extended_volume_profile,
    run_tree_feature_research,
)
from quant_system.research_os.two_stage_sim import run_two_stage_simulation


# ---------------------------------------------------------------------------
# HMM 体制拟合缓存：同一份 K 线在短时间内被多个 HTTP 请求复用时不再重复训练，
# 避免"每个请求都重训一次 HMM"导致的延迟与 CPU 抖动。
# ---------------------------------------------------------------------------
_HMM_CACHE: dict[tuple[str, int, str], tuple[float, dict[str, Any]]] = {}
_HMM_CACHE_LOCK = threading.Lock()
_HMM_CACHE_TTL_S = 180.0
_HMM_CACHE_MAX = 64


def _hmm_cache_key(candles: Sequence[Mapping[str, Any]], interval: str) -> tuple[str, int, str]:
    n = len(candles)
    h = hashlib.sha1()
    h.update(str(interval).encode("utf-8"))
    h.update(int(n).to_bytes(8, "little"))
    for row in (candles[0], candles[-1]):
        for k in ("t", "o", "h", "l", "c", "v"):
            try:
                val = float(row.get(k) or 0.0)  # type: ignore[union-attr]
            except (TypeError, ValueError):
                val = 0.0
            h.update(np.float64(val).tobytes())
    return str(interval), n, h.hexdigest()


def _fit_hmm_cached(
    candles: Sequence[Mapping[str, Any]],
    *,
    interval: str = "15m",
    **kwargs: Any,
) -> dict[str, Any]:
    """带 TTL 缓存的 HMM 拟合包装（仅缓存成功结果；K 线长度/首尾行情变化即失效）。"""
    if len(candles) < 28:
        return {"ok": False}
    key = _hmm_cache_key(candles, interval)
    now = time.monotonic()
    with _HMM_CACHE_LOCK:
        hit = _HMM_CACHE.get(key)
        if hit is not None and (now - hit[0]) <= _HMM_CACHE_TTL_S:
            return hit[1]
    res = fit_hmm_regimes(candles, interval=interval, **kwargs)
    if res.get("ok"):
        with _HMM_CACHE_LOCK:
            _HMM_CACHE[key] = (now, res)
            if len(_HMM_CACHE) > _HMM_CACHE_MAX:
                for stale in list(_HMM_CACHE)[: len(_HMM_CACHE) - _HMM_CACHE_MAX]:
                    _HMM_CACHE.pop(stale, None)
    return res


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
    candles_override: Sequence[dict[str, Any]] | None = None,
    runtime_config_path: Path | None = None,
    secrets_path: Path | None = None,
    warehouse_path: Path = DEFAULT_WAREHOUSE_PATH,
    allow_synthetic_fallback: bool = True,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """优先从本机 DuckDB 富数据仓读取深度历史（3,000~10,000 根非裸 K），不足时再查实时接口，并强制附带 L1/L2/L3 裸 K 评级。"""
    if candles_override is not None and len(candles_override) > 0:
        bars = list(candles_override)
        rich = assess_data_richness(bars, interval=interval, market=market)
        return bars, {
            "market": market,
            "symbol": symbol,
            "interval": interval,
            "source": "caller_supplied",
            "is_synthetic_fallback": False,
            "richness": rich,
            "note": f"调用方传入数据 · {len(bars)} 根 · {rich['label_cn']}",
        }

    lim = max(120, min(10000, int(limit)))

    # 1) 优先读取本机 DuckDB 富数据仓（真正深度非裸 K 训练数据）
    wh_bars = load_rich_bars_from_warehouse(market, symbol, interval, limit=lim, db_path=warehouse_path)
    if len(wh_bars) >= min(lim, 300):
        rich = assess_data_richness(wh_bars, interval=interval, market=market)
        src = str(wh_bars[-1].get("source") or "duckdb_warehouse")
        return wh_bars, {
            "market": market,
            "symbol": symbol,
            "interval": interval,
            "source": f"duckdb:{src}",
            "is_synthetic_fallback": src == "offline_deterministic_benchmark",
            "richness": rich,
            "note": f"DuckDB 富数据仓 ({src}) · {len(wh_bars)} 根 ({rich['span_days']} 天) · {rich['label_cn']}",
        }

    # 2) 回退到实时/公共行情接口（Binance Vision 现已完整保留 12 字段订单流）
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
            bars = res["candles"]
            rich = assess_data_richness(bars, interval=interval, market=market)
            return bars, {
                "market": res.get("market", market),
                "symbol": res.get("symbol", symbol),
                "interval": res.get("interval", interval),
                "venue": res.get("venue", venue or ""),
                "source": str(res.get("source") or "live"),
                "is_synthetic_fallback": False,
                "richness": rich,
                "note": f"实时行情源 ({res.get('source', 'live')}) · {len(bars)} 根 · {rich['label_cn']}",
            }
    except Exception:  # noqa: BLE001
        pass

    if not allow_synthetic_fallback:
        return [], {
            "market": market,
            "symbol": symbol,
            "interval": interval,
            "source": "unavailable",
            "is_synthetic_fallback": False,
            "richness": assess_data_richness([], interval=interval, market=market),
            "note": "无法获取实时或仓内行情数据",
        }

    bench = generate_deterministic_benchmark_candles(symbol=symbol, interval=interval, count=min(lim, 2000))
    rich = assess_data_richness(bench, interval=interval, market=market)
    return bench, {
        "market": market,
        "symbol": symbol,
        "interval": interval,
        "source": "offline_deterministic_benchmark",
        "is_synthetic_fallback": True,
        "richness": rich,
        "note": f"离线确定性基准数据（{len(bench)} 根，外网不可达且未同步仓时兜底，严禁作实盘决策）",
    }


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
    mkt = "tradfi" if (is_broad50 or raw_mkt in {"tradfi", "us_equity"}) else "crypto"
    default_pool = CRYPTO_RICH_UNIVERSE if mkt == "crypto" else (TRADFI_BROAD_50_UNIVERSE if is_broad50 else TRADFI_RICH_UNIVERSE)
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


def compute_kline_regime_overlay(candles: Sequence[dict[str, Any]], interval: str = "15m") -> dict[str, Any]:
    if len(candles) < 28:
        return {"ok": False, "current_regime": "range", "segments": [], "regimes": []}
    hmm = _fit_hmm_cached(candles, interval=interval, n_iter=18, smooth_min_run=3)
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
            "tradfi": list(TRADFI_RICH_UNIVERSE),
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
    return sync_rich_universe_to_warehouse(
        market=market,
        symbols=symbols,
        interval=interval,
        target_bars=target_bars,
        include_derivatives=include_derivatives,
        db_path=warehouse_path,
    )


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
        oos_ratio=oos_ratio,
        fee_bps_one_way=fee_bps_one_way,
    )
    res["data_meta"] = data_meta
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
    warehouse_path: Path = DEFAULT_WAREHOUSE_PATH,
    panel_override: Mapping[str, Sequence[dict[str, Any]]] | None = None,
    fast_mode: bool = False,
) -> dict[str, Any]:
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
        market="tradfi" if str(market).lower().startswith("tradfi") else "crypto",
        interval=interval,
        top_k=top_k,
        allow_short=allow_short,
        w_csmom=w_csmom,
        w_tsmom=w_tsmom,
        w_orderflow=w_orderflow,
        w_oi_fr=w_oi_fr,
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
        fast_mode=fast_mode,
    )
    res["data_meta"] = data_meta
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
    # 用副本避免把 data_meta/candles 等请求级字段写进缓存
    hmm = copy.deepcopy(_fit_hmm_cached(candles, interval=interval))
    if not hmm.get("ok"):
        hmm["data_meta"] = data_meta
        return hmm

    closes = np.array([max(float(c.get("c") or 0.0), 1e-12) for c in candles], dtype=np.float64)
    bh_ret = np.zeros(len(candles), dtype=np.float64)
    bh_ret[1:] = (closes[1:] - closes[:-1]) / closes[:-1]
    bh_breakdown = decompose_strategy_by_regime(bh_ret, hmm["regimes"], interval=interval)

    strategy_breakdown: list[dict[str, Any]] = []
    if formula:
        sim_res = run_two_stage_simulation(candles, formula=formula, interval=interval, market=market)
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
    entry_z: float = 0.85,
    exit_z: float = 0.15,
    allow_short: bool = True,
    signal_direction: int = 1,
    taker_fee_bps: float = 5.0,
    maker_fee_bps: float = 2.0,
    base_spread_bps: float = 2.0,
    impact_coeff: float = 1.6,
    queue_fill_prob: float = 0.72,
    funding_annual_bps: float = 900.0,
    target_vol_ann: float = 0.25,
    high_vol_scale: float = 0.35,
    max_dd_halt_pct: float = 12.0,
    n_trials_audit: int = 15,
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
    )
    res["data_meta"] = data_meta
    return res
