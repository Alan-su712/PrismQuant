"""PrismFlow-TradFi 与 PrismPulse-Crypto 内核求值、进化挖掘与跨所套利拆单处理器。"""

from __future__ import annotations

import math
from pathlib import Path

from quant_system.runtime_config import load_runtime_config


def generate_synthetic_tradfi_bars(
    symbols: tuple[str, ...] = ("SPY", "QQQ", "IWM", "AAPL", "MSFT", "NVDA"),
    *,
    n_bars: int = 90,
    seed: int = 42,
) -> dict[str, list]:
    """生成确定性多资产 OHLCV Bar 面板（用于离线内核评估与性能基准）。"""
    from datetime import datetime, timedelta, timezone
    import numpy as np
    from quant_system.data.bars import Bar

    rng = np.random.default_rng(seed)
    base_ts = datetime(2024, 1, 2, 14, 30, tzinfo=timezone.utc)
    bars_by_sym: dict[str, list[Bar]] = {}
    for idx, raw_sym in enumerate(symbols):
        sym = str(raw_sym).strip().upper()
        if not sym:
            continue
        drift = 0.0005 * (idx - max(0, len(symbols) // 2 - 1))
        rets = drift + 0.014 * rng.standard_normal(n_bars)
        prices = 100.0 * np.cumprod(1.0 + rets)
        sym_bars: list[Bar] = []
        for t in range(n_bars):
            close_px = float(prices[t])
            open_px = float(prices[t - 1]) if t > 0 else close_px * 0.998
            spread = abs(float(rng.normal(0.0, 0.005))) * close_px + 0.05
            high_px = max(open_px, close_px) + spread
            low_px = max(0.01, min(open_px, close_px) - spread)
            vol = float(120_000.0 * (1.0 + 0.18 * idx + abs(rng.normal())))
            sym_bars.append(
                Bar(
                    symbol=sym,
                    timestamp=base_ts + timedelta(days=t),
                    open=open_px,
                    high=high_px,
                    low=low_px,
                    close=close_px,
                    volume=vol,
                )
            )
        bars_by_sym[sym] = sym_bars
    if not bars_by_sym:
        raise ValueError("symbols 不能为空")
    return bars_by_sym


def build_kernels_overview_payload() -> dict:
    """汇总 PrismFlow-TradFi 与 PrismPulse-Crypto 两大自研内核的算子、契约与架构特性。"""
    from quant_system.prism_core.pulse_kernel import CryptoStrategyManifest
    from quant_system.tradfi_kernel import PRESET_MANIFESTS
    from quant_system.tradfi_kernel.ast_engine import VALID_FIELDS, _OPERATOR_SPECS

    operators = [
        {
            "name": spec.name,
            "arg_count": spec.arg_count,
            "param_names": list(spec.param_names),
            "param_defaults": list(spec.param_defaults),
            "min_values": list(spec.min_values),
        }
        for spec in _OPERATOR_SPECS.values()
    ]
    presets = [
        {
            "manifest_id": m.manifest_id,
            "name": m.name,
            "description": m.description,
            "formulas": [{"formula": f, "weight": w} for f, w in m.alpha_expressions],
            "top_k": m.top_k,
            "rebalance_every_n_bars": m.rebalance_every_n_bars,
            "use_rmt_denoising": m.use_rmt_denoising,
        }
        for m in PRESET_MANIFESTS.values()
    ]
    crypto_manifest = CryptoStrategyManifest()
    return {
        "ok": True,
        "service": "PrismQuant",
        "tradfi_kernel": {
            "name": "PrismFlow-TradFi",
            "fields": sorted(VALID_FIELDS),
            "operators": operators,
            "preset_manifests": presets,
            "architecture": [
                "Pure-NumPy (T, N) AST compiler without eval/exec",
                "Causal PitGate zero-lookahead guard with recursive lookback inference",
                "Canonical-key DAG common-subexpression cache",
                "Marchenko-Pastur RMT spectral denoising portfolio allocator",
            ],
        },
        "pulse_kernel": {
            "name": "PrismPulse-Crypto",
            "default_manifest": crypto_manifest.to_dict(),
            "components": [
                "ContKukanovStoikovOFI",
                "RollingVPINTracker",
                "HawkesCascadeEstimator",
                "MicrostructureReflexShield",
                "QueueAwarePerpSimulator",
                "PrismPulseOrchestrator",
            ],
            "architecture": [
                "Cont-Kukanov-Stoikov L1/L2 order flow imbalance Z-Score",
                "Volume-bucketed VPIN informed flow toxicity tracker",
                "Self-exciting Hawkes cascade liquidation shield",
                "Queue-position aware perpetual maker fill simulator & tiered MMR liquidation",
            ],
        },
    }


def _parse_tradfi_formulas(raw_formulas: object) -> tuple[tuple[str, float], ...]:
    from quant_system.tradfi_kernel.ast_engine import compile_expression

    if isinstance(raw_formulas, str):
        items: list[object] = [raw_formulas]
    elif isinstance(raw_formulas, list):
        items = raw_formulas
    else:
        raise ValueError("formulas 必须是公式字符串或公式列表")
    if not items:
        raise ValueError("formulas 不能为空列表")

    parsed: list[tuple[str, float]] = []
    for idx, item in enumerate(items):
        if isinstance(item, str):
            formula = item.strip()
            weight = 1.0
        elif isinstance(item, dict):
            formula = str(item.get("formula") or "").strip()
            raw_w = item.get("weight", 1.0)
            try:
                weight = float(raw_w)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"第 {idx + 1} 条公式权重无效: {raw_w!r}") from exc
        elif isinstance(item, (list, tuple)) and len(item) == 2:
            formula = str(item[0] or "").strip()
            try:
                weight = float(item[1])
            except (TypeError, ValueError) as exc:
                raise ValueError(f"第 {idx + 1} 条公式权重无效: {item[1]!r}") from exc
        else:
            raise ValueError(f"第 {idx + 1} 条公式格式无效")

        if not math.isfinite(weight) or weight == 0.0:
            raise ValueError(f"第 {idx + 1} 条公式权重必须为非零有限数值")
        # 严格预编译 AST（非法语法/未知算子/危险调用立即抛出 ValueError）
        compile_expression(formula)
        parsed.append((formula, weight))
    return tuple(parsed)


def evaluate_tradfi_kernel_payload(body: dict) -> dict:
    """运行 PrismFlow-TradFi AST 编译求值与 RMT 去噪目标权重分配。"""
    from quant_system.tradfi_kernel import PRESET_MANIFESTS, PrismFlowKernel, TradFiStrategyManifest

    raw_symbols = body.get("symbols")
    if raw_symbols is None:
        symbols = ("SPY", "QQQ", "IWM", "AAPL", "MSFT", "NVDA")
    elif isinstance(raw_symbols, list) and raw_symbols:
        cleaned = [str(s or "").strip().upper() for s in raw_symbols if str(s or "").strip()]
        if not cleaned:
            raise ValueError("symbols 不能为空")
        symbols = tuple(dict.fromkeys(cleaned))
    else:
        raise ValueError("symbols 必须是非空字符串数组")

    if "formulas" in body and body.get("formulas") is not None:
        alpha_exprs = _parse_tradfi_formulas(body.get("formulas"))
        manifest = TradFiStrategyManifest(
            manifest_id="custom_ast_eval",
            name="Custom AST Evaluation",
            description="User-supplied AST factor evaluation",
            alpha_expressions=alpha_exprs,
            top_k=min(5, len(symbols)),
        )
    else:
        manifest_id = str(body.get("manifest_id") or "prismflow_qvm_momentum").strip()
        if manifest_id not in PRESET_MANIFESTS:
            raise ValueError(f"未知预设策略 manifest_id: {manifest_id!r}")
        base_m = PRESET_MANIFESTS[manifest_id]
        manifest = TradFiStrategyManifest(
            manifest_id=base_m.manifest_id,
            name=base_m.name,
            description=base_m.description,
            alpha_expressions=base_m.alpha_expressions,
            rebalance_every_n_bars=base_m.rebalance_every_n_bars,
            top_k=min(base_m.top_k, len(symbols)),
            max_weight=base_m.max_weight,
            gross_exposure=base_m.gross_exposure,
            cost_bps=base_m.cost_bps,
            use_rmt_denoising=base_m.use_rmt_denoising,
            turnover_penalty=base_m.turnover_penalty,
            vol_lookback=base_m.vol_lookback,
        )

    raw_n_bars = body.get("lookback_bars", 90)
    try:
        n_bars = int(raw_n_bars)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"无效的 lookback_bars: {raw_n_bars!r}") from exc
    n_bars = max(30, min(500, n_bars))

    bars_by_sym: dict[str, list] | None = None
    data_source = "synthetic"
    try:
        from quant_system.strategy.dynamic_universe import _load_cached_parquet_bars_for_live

        cached = _load_cached_parquet_bars_for_live()
        if cached and all(sym in cached and len(cached[sym]) >= max(30, n_bars) for sym in symbols):
            bars_by_sym = {sym: cached[sym][-n_bars:] for sym in symbols}
            data_source = "cache"
    except Exception:  # noqa: BLE001
        bars_by_sym = None

    if bars_by_sym is None:
        bars_by_sym = generate_synthetic_tradfi_bars(symbols=symbols, n_bars=n_bars, seed=42)
        data_source = "synthetic"

    kernel = PrismFlowKernel()
    res = kernel.evaluate_live_targets(bars_by_sym, manifest=manifest)
    return {
        "ok": True,
        "kernel": "PrismFlow-TradFi",
        "manifest_id": manifest.manifest_id,
        "data_source": data_source,
        "bars_per_symbol": n_bars,
        "symbols": list(res["symbols"]),
        "required_lookback": int(res["required_lookback"]),
        "dag_cache_hits": int(res["dag_cache_hits"]),
        "alpha_scores": res["alpha_scores"],
        "target_weights": res["target_weights"],
    }


def evaluate_crypto_kernel_telemetry(
    body: dict,
    *,
    runtime_config_path: Path | None = None,
) -> dict:
    """运行 PrismPulse-Crypto 微结构护盾诊断与全天候动态风险预算路由。"""
    from quant_system.prism_core.pulse_kernel import (
        MicrostructureReflexShield,
        OrderBookTopSnapshot,
        PrismPulseOrchestrator,
    )

    rt_cfg = load_runtime_config(runtime_config_path)
    symbol = str(body.get("symbol") or "BTCUSDT").strip().upper()
    if not symbol:
        raise ValueError("symbol 不能为空")
    from quant_system.runtime_config import is_crypto_venue

    req_venue = str(body.get("venue") or rt_cfg.venue or "binance").strip().lower()
    venue = req_venue if is_crypto_venue(req_venue) else "binance"

    try:
        ker_15m = float(body.get("ker_15m", 0.34))
        funding_pct = float(body.get("annualized_funding_pct", 12.0))
        dd_pct = float(body.get("current_dd_pct", 0.0))
    except (TypeError, ValueError) as exc:
        raise ValueError("ker_15m / annualized_funding_pct / current_dd_pct 必须为数值") from exc
    if not (math.isfinite(ker_15m) and math.isfinite(funding_pct) and math.isfinite(dd_pct)):
        raise ValueError("微结构参数必须为有限数值")

    shield = MicrostructureReflexShield()
    raw_books = body.get("book_snapshots")
    raw_trades = body.get("trades")
    data_source = "synthetic_stream"
    events_processed = 0

    if raw_books is not None or raw_trades is not None:
        if raw_books is not None and not isinstance(raw_books, list):
            raise ValueError("book_snapshots 必须是列表")
        if raw_trades is not None and not isinstance(raw_trades, list):
            raise ValueError("trades 必须是列表")
        for idx, b in enumerate(raw_books or []):
            if not isinstance(b, dict):
                raise ValueError(f"book_snapshots[{idx}] 必须是对象")
            try:
                snap = OrderBookTopSnapshot(
                    symbol=symbol,
                    timestamp_ms=int(b.get("timestamp_ms", 1_700_000_000_000 + idx * 100)),
                    bid_px=float(b["bid_px"]),
                    bid_sz=float(b.get("bid_sz", 1.0)),
                    ask_px=float(b["ask_px"]),
                    ask_sz=float(b.get("ask_sz", 1.0)),
                    mark_px=float(b.get("mark_px", 0.0)),
                )
            except (KeyError, TypeError, ValueError) as exc:
                raise ValueError(f"book_snapshots[{idx}] 字段缺失或无效") from exc
            shield.on_book_snapshot(snap)
            events_processed += 1
        for idx, tr in enumerate(raw_trades or []):
            if not isinstance(tr, dict):
                raise ValueError(f"trades[{idx}] 必须是对象")
            try:
                shield.on_trade(
                    symbol=symbol,
                    timestamp_ms=int(tr.get("timestamp_ms", 1_700_000_000_050 + idx * 100)),
                    price=float(tr["price"]),
                    size=float(tr["size"]),
                    is_buyer_maker=tr.get("is_buyer_maker"),
                    side=tr.get("side"),
                )
            except (KeyError, TypeError, ValueError) as exc:
                raise ValueError(f"trades[{idx}] 字段缺失或无效") from exc
            events_processed += 1
        data_source = "request_payload"
    else:
        live_tick = None
        try:
            from quant_system.prism_core.realtime.ws_stream import get_realtime_feed

            feed = get_realtime_feed(venue, auto_start=False)
            if feed is not None:
                all_snaps = feed.all_snapshots()
                live_tick = all_snaps.get(symbol)
        except Exception:  # noqa: BLE001
            live_tick = None

        if (
            isinstance(live_tick, dict)
            and float(live_tick.get("bid") or 0.0) > 0.0
            and float(live_tick.get("ask") or 0.0) > 0.0
        ):
            bid_px = float(live_tick["bid"])
            ask_px = float(live_tick["ask"])
            mark_px = float(live_tick.get("mark_price") or 0.5 * (bid_px + ask_px))
            ts_ms = int(live_tick.get("last_update_ms") or 1_700_000_000_000)
            buy_v = max(0.0, float(live_tick.get("buy_vol_15s") or 10_000.0))
            sell_v = max(0.0, float(live_tick.get("sell_vol_15s") or 10_000.0))
            shield.on_book_snapshot(OrderBookTopSnapshot(symbol, ts_ms - 500, bid_px, 8.0, ask_px, 8.0, mark_px))
            shield.on_book_snapshot(OrderBookTopSnapshot(symbol, ts_ms, bid_px, 9.5, ask_px, 7.5, mark_px))
            mid = 0.5 * (bid_px + ask_px)
            if mid > 0:
                shield.on_trade(symbol, ts_ms - 200, mid, buy_v / mid, side="BUY")
                shield.on_trade(symbol, ts_ms, mid, sell_v / mid, side="SELL")
            events_processed = 4
            data_source = "live_ws_snapshot"
        else:
            base_ts = 1_700_000_000_000
            for idx in range(6):
                px = 65_000.0 + idx * 4.0
                shield.on_book_snapshot(
                    OrderBookTopSnapshot(
                        symbol,
                        base_ts + idx * 200,
                        px - 1.5,
                        4.0 + (idx % 2) * 0.5,
                        px + 1.5,
                        4.0,
                        px,
                    )
                )
                shield.on_trade(
                    symbol=symbol,
                    timestamp_ms=base_ts + idx * 200 + 50,
                    price=px,
                    size=0.35,
                    side="BUY" if idx % 2 == 0 else "SELL",
                )
                events_processed += 2

    diag = shield.evaluate(symbol)
    plan = PrismPulseOrchestrator().allocate(
        diag,
        ker_15m=ker_15m,
        annualized_funding_pct=funding_pct,
        current_dd_pct=dd_pct,
    )
    return {
        "ok": True,
        "kernel": "PrismPulse-Crypto",
        "symbol": symbol,
        "venue": venue,
        "data_source": data_source,
        "events_processed": events_processed,
        "ofi_zscore": diag.ofi_zscore,
        "vpin_toxicity": diag.vpin_toxicity,
        "hawkes_intensity": diag.hawkes_intensity,
        "spread_bps": diag.spread_bps,
        "shield_active": diag.shield_active,
        "regime_hint": diag.regime_hint,
        "recommended_maker_offset_bps": diag.recommended_maker_offset_bps,
        "directional_budget_pct": plan.directional_budget_pct,
        "funding_carry_budget_pct": plan.funding_carry_budget_pct,
        "cash_reserve_pct": plan.cash_reserve_pct,
        "execution_tactic": plan.execution_tactic,
        "diagnostics": diag.to_dict(),
        "allocation": plan.to_dict(),
    }


def evolve_tradfi_kernel_payload(body: dict) -> dict:
    """运行 PrismFlow-TradFi 符号因子遗传进化挖掘与 DSR 防过拟合门禁筛选。"""
    from quant_system.tradfi_kernel.symbolic_evolver import SymbolicAlphaEvolver

    raw_gen = body.get("generations", 3)
    raw_pop = body.get("population_size", 12)
    try:
        generations = int(raw_gen)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"无效的 generations: {raw_gen!r}") from exc
    try:
        population_size = int(raw_pop)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"无效的 population_size: {raw_pop!r}") from exc

    if generations < 1:
        raise ValueError("generations 必须 >= 1")
    if population_size < 2:
        raise ValueError("population_size 必须 >= 2")
    generations = min(6, generations)
    population_size = min(24, population_size)

    raw_symbols = body.get("symbols")
    if raw_symbols is None:
        symbols = ("SPY", "QQQ", "IWM", "AAPL", "MSFT", "NVDA")
    elif isinstance(raw_symbols, list) and len(raw_symbols) >= 2:
        cleaned = [str(s or "").strip().upper() for s in raw_symbols if str(s or "").strip()]
        symbols = tuple(dict.fromkeys(cleaned))
        if len(symbols) < 2:
            raise ValueError("symbols 至少需要 2 个不同标的")
    else:
        raise ValueError("symbols 必须是至少包含 2 个标的的数组")

    raw_n_bars = body.get("lookback_bars", 90)
    try:
        n_bars = int(raw_n_bars)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"无效的 lookback_bars: {raw_n_bars!r}") from exc
    n_bars = max(45, min(500, n_bars))

    raw_top_k = body.get("top_k", 5)
    try:
        top_k = max(1, min(10, int(raw_top_k)))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"无效的 top_k: {raw_top_k!r}") from exc

    bars_by_sym: dict[str, list] | None = None
    data_source = "synthetic"
    try:
        from quant_system.strategy.dynamic_universe import _load_cached_parquet_bars_for_live

        cached = _load_cached_parquet_bars_for_live()
        if cached and all(sym in cached and len(cached[sym]) >= n_bars for sym in symbols):
            bars_by_sym = {sym: cached[sym][-n_bars:] for sym in symbols}
            data_source = "cache"
    except Exception:  # noqa: BLE001
        bars_by_sym = None

    if bars_by_sym is None:
        bars_by_sym = generate_synthetic_tradfi_bars(symbols=symbols, n_bars=n_bars, seed=42)
        data_source = "synthetic"

    evolver = SymbolicAlphaEvolver()
    res = evolver.evolve(
        bars_by_sym,
        generations=generations,
        population_size=population_size,
        top_k=top_k,
        seed=42,
    )

    candidates = [c.to_dict() for c in res["candidates"]]
    top_cand = candidates[0] if candidates else {}
    manifest_obj = res["manifest"]
    manifest_dict = {
        "manifest_id": manifest_obj.manifest_id,
        "name": manifest_obj.name,
        "description": manifest_obj.description,
        "alpha_expressions": [{"formula": f, "weight": float(w)} for f, w in manifest_obj.alpha_expressions],
        "top_k": int(manifest_obj.top_k),
        "max_weight": float(manifest_obj.max_weight),
        "use_rmt_denoising": bool(manifest_obj.use_rmt_denoising),
    }

    evolution = {
        "kernel": "PrismFlow-TradFi",
        "data_source": data_source,
        "bars_per_symbol": int(n_bars),
        "symbols": list(symbols),
        "generations": int(generations),
        "population_size": int(population_size),
        "total_trials": int(res["total_trials"]),
        "trials_sharpe_std": float(res["trials_sharpe_std"]),
        "passed_count": int(res["passed_count"]),
        "split_idx": int(res["split_idx"]),
        "oos_start": int(res["oos_start"]),
        "dag_cache_hits": int(res["dag_cache_hits"]),
        "elapsed_ms": round(float(res["elapsed_ms"]), 3),
        "top_formula": str(top_cand.get("formula") or ""),
        "oos_mean_ic": float(top_cand.get("oos_mean_ic") or 0.0),
        "oos_ic_tstat": float(top_cand.get("oos_ic_tstat") or 0.0),
        "deflated_sharpe_prob": float(top_cand.get("deflated_sharpe_prob") or 0.0),
        "candidates": candidates,
        "manifest": manifest_dict,
        "recommended_weights": {k: float(v) for k, v in res["recommended_weights"].items()},
    }
    return {"ok": True, "evolution": evolution}


def evaluate_crypto_arb_scan(body: dict, *, default_allow_network: bool = False) -> dict:
    """扫描 Binance / Bybit / OKX 跨所资金费率套利并生成 Almgren-Chriss 最优冲击拆单计划。"""
    from quant_system.prism_core.pulse_kernel.almgren_chriss_exec import AlmgrenChrissExecutionPlanner
    from quant_system.prism_core.pulse_kernel.cross_exchange_arb import (
        DEFAULT_ARB_SYMBOLS,
        CrossExchangeOmniArbEngine,
    )

    raw_notional = body.get("notional_usd", 5000.0)
    try:
        notional_usd = float(raw_notional)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"无效的 notional_usd: {raw_notional!r}") from exc
    if not math.isfinite(notional_usd) or notional_usd <= 0.0:
        raise ValueError("notional_usd 必须为正有限数值")
    notional_usd = min(50_000_000.0, notional_usd)

    raw_allow_net = body.get("allow_network")
    allow_network = bool(default_allow_network) if raw_allow_net is None else bool(raw_allow_net)

    symbol = str(body.get("symbol") or "BTCUSDT").strip().upper()
    if not symbol:
        raise ValueError("symbol 不能为空")

    raw_side = str(body.get("side") or "BUY").strip().upper()
    if raw_side not in {"BUY", "SELL"}:
        raise ValueError("side 必须为 BUY 或 SELL")

    scan_symbols = (
        DEFAULT_ARB_SYMBOLS
        if symbol in DEFAULT_ARB_SYMBOLS
        else (symbol, *DEFAULT_ARB_SYMBOLS)
    )
    arb_engine = CrossExchangeOmniArbEngine()
    arb_res = arb_engine.scan_live_or_synthetic(
        symbols=scan_symbols,
        allow_network=allow_network,
    )

    ref_quote: dict | None = None
    quotes_by_venue = arb_res.get("quotes_by_venue") or {}
    preferred_venue = None
    for opp in arb_res.get("opportunities") or []:
        if str(opp.get("symbol") or "").upper() == symbol:
            preferred_venue = str(opp.get("long_venue") or "").lower()
            break
    if preferred_venue and isinstance(quotes_by_venue.get(preferred_venue), dict):
        ref_quote = quotes_by_venue[preferred_venue].get(symbol)
    if ref_quote is None:
        for sym_map in quotes_by_venue.values():
            if isinstance(sym_map, dict) and symbol in sym_map:
                ref_quote = sym_map[symbol]
                break

    mark_price = float((ref_quote or {}).get("mark_price") or 94250.0)
    spread_bps = max(0.2, float((ref_quote or {}).get("spread_bps") or 1.2))
    maker_fee_bps = float((ref_quote or {}).get("maker_fee_bps") or 2.0)
    taker_fee_bps = float((ref_quote or {}).get("taker_fee_bps") or 5.0)
    half_spread = mark_price * (spread_bps / 20_000.0)
    bid_px = max(1e-8, mark_price - half_spread)
    ask_px = max(bid_px + 1e-8, mark_price + half_spread)

    base_qty = max(1e-4, notional_usd / max(mark_price, 1e-8))
    bid_sz = round(base_qty * 2.4, 6)
    ask_sz = round(base_qty * 1.7, 6)

    planner = AlmgrenChrissExecutionPlanner(
        default_maker_fee_bps=maker_fee_bps,
        default_taker_fee_bps=taker_fee_bps,
    )
    exec_plan = planner.plan(
        symbol=symbol,
        side=raw_side,
        total_notional_usd=notional_usd,
        mid_price=mark_price,
        bid_px=bid_px,
        ask_px=ask_px,
        bid_sz=bid_sz,
        ask_sz=ask_sz,
        volatility_15m_pct=float(body.get("volatility_15m_pct", 0.85)),
        horizon_seconds=max(30, min(3600, int(body.get("horizon_seconds", 120)))),
        n_slices=max(2, min(20, int(body.get("n_slices", 6)))),
        risk_aversion=float(body.get("risk_aversion", 1.5e-5)),
        temp_impact_bps=float(body.get("temp_impact_bps", 3.8)),
        maker_fee_bps=maker_fee_bps,
        taker_fee_bps=taker_fee_bps,
    ).to_dict()

    return {
        "ok": True,
        "arb": arb_res,
        "execution_plan": exec_plan,
    }


__all__ = [
    "_parse_tradfi_formulas",
    "build_kernels_overview_payload",
    "evaluate_crypto_arb_scan",
    "evaluate_crypto_kernel_telemetry",
    "evaluate_tradfi_kernel_payload",
    "evolve_tradfi_kernel_payload",
    "generate_synthetic_tradfi_bars",
]
