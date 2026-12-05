"""Unified V5 Experimental Lab Orchestration Service (Web Dashboard + CLI Console).

Bridges local runtime artifacts (paper ledger, OPRA option snapshots, risk radar,
H19 watchlist, and 2026 UnifiedLLMClient) with the four V5 experimental engines:
  1. Black-Swan Counterfactual Crisis Sandbox (`black_swan_sandbox`)
  2. OPRA Dealer GEX & Breeden-Litzenberger RND (`dealer_gex_rnd`)
  3. Adversarial Bull/Bear/CRO Investment Committee (`adversarial_ic_debate`)
  4. RMT Eigenvalue Denoising & SPD Fisher-Rao Geodesic (`rmt_fisher_rao`)
"""

from __future__ import annotations

import json
import math
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

import numpy as np

from quant_system.experimental.adversarial_ic_debate import run_adversarial_ic_debate
from quant_system.experimental.black_swan_sandbox import (
    DEFAULT_SHADOW_BASKET,
    list_crisis_scenarios,
    run_black_swan_sandbox,
)
from quant_system.experimental.dealer_gex_rnd import (
    analyze_dealer_gex_and_rnd,
    load_symbol_chain_or_synthetic,
)
from quant_system.experimental.rmt_fisher_rao import analyze_rmt_fisher_rao_regime
from quant_system.llm.provider_gateway import UnifiedLLMClient
from quant_system.runtime_config import load_runtime_config


def _read_json_dict(path: Path | None) -> dict[str, Any]:
    if path is None or not Path(path).is_file():
        return {}
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def resolve_portfolio_for_lab(
    *,
    paper_ledger_path: Path | None = None,
    risk_radar_path: Path | None = None,
    default_capital: float = 10_000.0,
) -> tuple[dict[str, float], float, str]:
    """Extract current portfolio weights & equity from paper ledger or shadow basket."""
    ledger = _read_json_dict(paper_ledger_path)
    cash = float(ledger.get("cash", default_capital) or default_capital)
    positions = ledger.get("positions") if isinstance(ledger.get("positions"), dict) else {}
    mv_map: dict[str, float] = {}
    pos_mv_sum = 0.0
    for sym, pos in positions.items():
        if not isinstance(pos, dict):
            continue
        qty = float(pos.get("quantity", 0.0) or 0.0)
        avg_px = float(pos.get("avg_price", 0.0) or 0.0)
        mv = float(pos.get("market_value", qty * avg_px) or (qty * avg_px))
        if qty > 0 and mv > 1.0:
            mv_map[str(sym).strip().upper()] = mv
            pos_mv_sum += mv

    equity = max(100.0, cash + pos_mv_sum) if (positions or "cash" in ledger) else max(100.0, default_capital)
    if mv_map and pos_mv_sum > 0:
        weights = {sym: mv / equity for sym, mv in mv_map.items()}
        return weights, equity, "active_holdings"

    radar = _read_json_dict(risk_radar_path)
    radar_pos = radar.get("positions") if isinstance(radar.get("positions"), list) else []
    if radar_pos:
        r_weights: dict[str, float] = {}
        for row in radar_pos[:8]:
            if isinstance(row, dict) and row.get("symbol") and float(row.get("weight_pct", 0.0) or 0.0) > 0.5:
                r_weights[str(row["symbol"]).strip().upper()] = float(row["weight_pct"]) / 100.0
        if r_weights:
            return r_weights, equity, "radar_readonly_holdings"

    return dict(DEFAULT_SHADOW_BASKET), equity, "shadow_target_basket"


def list_available_gex_symbols(options_dir: Path | None = None) -> list[str]:
    defaults = ["SPY", "QQQ", "NVDA", "AVGO", "MU", "MSFT", "AMD", "ORCL"]
    found: list[str] = []
    if options_dir is not None and Path(options_dir).is_dir():
        day_dirs = sorted(
            (
                d for d in Path(options_dir).iterdir()
                if d.is_dir() and len(d.name) == 10 and d.name[4] == "-" and d.name[7] == "-"
            ),
            reverse=True,
        )
        if day_dirs:
            for pq in sorted(day_dirs[0].glob("*.parquet")):
                sym = pq.stem.strip().upper()
                if sym and sym not in found:
                    found.append(sym)
    for d_sym in defaults:
        if d_sym not in found:
            found.append(d_sym)
    return found[:16]


def compute_lab_rmt_snapshot(
    *,
    risk_radar_path: Path | None = None,
    options_dir: Path | None = None,
) -> dict[str, Any]:
    """Compute RMT spectrum & Fisher-Rao geodesic regime calibrated to local vol surface."""
    symbols = ["SPY", "QQQ", "NVDA", "AVGO", "MSFT", "META", "AMD", "MU"]
    radar = _read_json_dict(risk_radar_path)
    radar_rows = radar.get("positions") if isinstance(radar.get("positions"), list) else []
    iv_by_sym: dict[str, float] = {}
    term_by_sym: dict[str, float] = {}
    for row in radar_rows:
        if isinstance(row, dict) and row.get("symbol"):
            s = str(row["symbol"]).strip().upper()
            if row.get("iv_30d") is not None:
                iv_by_sym[s] = float(row["iv_30d"])
            if row.get("term_ratio") is not None:
                term_by_sym[s] = float(row["term_ratio"])

    if not iv_by_sym and options_dir is not None and Path(options_dir).is_dir():
        day_dirs = sorted(
            (
                d for d in Path(options_dir).iterdir()
                if d.is_dir() and len(d.name) == 10 and d.name[4] == "-" and d.name[7] == "-"
            ),
            reverse=True,
        )
        if day_dirs:
            import pandas as pd

            for pq in sorted(day_dirs[0].glob("*.parquet"))[:8]:
                try:
                    df = pd.read_parquet(pq, columns=["iv", "dte"])
                    near = df[(df["dte"] >= 15) & (df["dte"] <= 45)]["iv"].dropna()
                    far = df[(df["dte"] > 45) & (df["dte"] <= 120)]["iv"].dropna()
                    if not near.empty:
                        iv30 = float(near.median())
                        iv90 = float(far.median()) if not far.empty else iv30
                        iv_by_sym[pq.stem.upper()] = iv30
                        term_by_sym[pq.stem.upper()] = iv30 / max(0.05, iv90)
                except Exception:  # noqa: BLE001
                    continue

    if iv_by_sym:
        ordered = list(iv_by_sym.keys())[:8]
        for s in symbols:
            if len(ordered) >= 8:
                break
            if s not in ordered:
                ordered.append(s)
        symbols = ordered

    n_assets = len(symbols)
    t_total = 64
    rng = np.random.default_rng(20261126)

    # Prior 44-day calm baseline vs recent 20-day correlation/vol regime
    avg_term = float(np.mean([term_by_sym.get(s, 0.96) for s in symbols]))
    stress_corr = min(0.88, max(0.32, 0.38 + 0.42 * max(0.0, avg_term - 0.95)))
    calm_corr = 0.34

    vols_daily = np.array(
        [max(0.008, float(iv_by_sym.get(s, 0.28)) / np.sqrt(252.0)) for s in symbols],
        dtype=np.float64,
    )
    calm_vols = vols_daily * 0.78
    recent_vols = vols_daily * min(1.8, max(0.9, avg_term))

    c_prior = np.full((n_assets, n_assets), calm_corr, dtype=np.float64)
    np.fill_diagonal(c_prior, 1.0)
    c_recent = np.full((n_assets, n_assets), stress_corr, dtype=np.float64)
    np.fill_diagonal(c_recent, 1.0)

    ret_prior = (rng.standard_normal((t_total - 20, n_assets)) @ np.linalg.cholesky(c_prior).T) * calm_vols[None, :]
    ret_recent = (rng.standard_normal((20, n_assets)) @ np.linalg.cholesky(c_recent).T) * recent_vols[None, :]
    mat = np.vstack([ret_prior, ret_recent])

    res = analyze_rmt_fisher_rao_regime(mat, symbols=symbols, recent_window=20, baseline_window=t_total)
    res["data_source"] = "opra_vol_calibrated" if iv_by_sym else "baseline_manifold"
    return res


def run_lab_gex_request(
    symbol: str = "SPY",
    *,
    options_snapshots_dir: Path | None = None,
) -> dict[str, Any]:
    sym = str(symbol or "SPY").strip().upper()[:12] or "SPY"
    df, src, snap_date = load_symbol_chain_or_synthetic(sym, options_snapshots_dir)
    return analyze_dealer_gex_and_rnd(df, symbol=sym, data_source=src, snapshot_date=snap_date)


def run_lab_stress_request(
    body: dict[str, Any] | None = None,
    *,
    runtime_config_path: Path | None = None,
    paper_ledger_path: Path | None = None,
    risk_radar_path: Path | None = None,
) -> dict[str, Any]:
    payload = body if isinstance(body, dict) else {}
    rt_cfg = load_runtime_config(runtime_config_path)
    weights, equity, src = resolve_portfolio_for_lab(
        paper_ledger_path=paper_ledger_path,
        risk_radar_path=risk_radar_path,
        default_capital=rt_cfg.paper_capital_usd,
    )
    custom_weights = payload.get("weights") if isinstance(payload.get("weights"), dict) else None
    stop_pct = float(rt_cfg.risk_overrides.get("intraday_stop_loss_pct", 0.085) or 0.085)
    cb_pct = float(rt_cfg.risk_overrides.get("daily_loss_limit_pct", 0.080) or 0.080)
    if "hard_stop_pct" in payload and payload["hard_stop_pct"] is not None:
        raw_s = float(payload["hard_stop_pct"])
        if math.isfinite(raw_s) and raw_s > 0.0:
            stop_pct = min(0.95, raw_s / 100.0 if raw_s > 1.0 else raw_s)

    raw_eq = float(payload.get("initial_equity") or equity)
    safe_eq = raw_eq if (math.isfinite(raw_eq) and 10.0 <= raw_eq <= 1e9) else equity
    safe_paths = max(50, min(10_000, int(payload.get("n_paths") or 1000)))
    safe_horizon = max(2, min(252, int(payload.get("horizon_days") or 20)))

    res = run_black_swan_sandbox(
        scenario=str(payload.get("scenario") or "lehman_2008"),
        portfolio_weights=custom_weights or weights,
        initial_equity=safe_eq,
        hard_stop_pct=stop_pct,
        daily_circuit_breaker_pct=cb_pct,
        n_paths=safe_paths,
        horizon_days=safe_horizon,
        seed=int(payload.get("seed") or 42),
    )
    if custom_weights is None:
        res["portfolio_source"] = src
    return res


def run_lab_debate_request(
    body: dict[str, Any] | None = None,
    *,
    runtime_config_path: Path | None = None,
    secrets_path: Path | None = None,
    options_snapshots_dir: Path | None = None,
    risk_radar_path: Path | None = None,
    h19_watchlist_path: Path | None = None,
    llm_runner: Callable[[str, str], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    payload = body if isinstance(body, dict) else {}
    rt_cfg = load_runtime_config(runtime_config_path)
    sym = str(payload.get("symbol") or "NVDA").strip().upper()[:12] or "NVDA"
    mode = str(payload.get("mode") or "heuristic").strip().lower()
    lang = str(payload.get("lang") or rt_cfg.language or "zh-CN")

    gex_info = run_lab_gex_request(sym, options_snapshots_dir=options_snapshots_dir)
    rnd = gex_info.get("rnd") or {}

    ctx: dict[str, Any] = {
        "spot": gex_info.get("spot"),
        "gamma_regime": gex_info.get("gamma_regime", "POSITIVE_PINNING"),
        "zero_gamma_flip": gex_info.get("zero_gamma_flip"),
        "iv_30d": float(rnd.get("atm_iv_pct", 30.0)) / 100.0,
        "term_ratio_30_90": 0.98,
        "left_tail_10pct_prob": float(rnd.get("left_tail_10pct_prob", 12.0)),
        "return_20d": 0.05,
        "return_60d": 0.12,
        "composite_score": 0.16,
        "weight_pct": 0.0,
        "has_recent_8k": False,
    }

    radar = _read_json_dict(risk_radar_path)
    for row in (radar.get("positions") or []):
        if isinstance(row, dict) and str(row.get("symbol") or "").upper() == sym:
            if row.get("iv_30d") is not None:
                ctx["iv_30d"] = float(row["iv_30d"])
            if row.get("term_ratio") is not None:
                ctx["term_ratio_30_90"] = float(row["term_ratio"])
            if row.get("weight_pct") is not None:
                ctx["weight_pct"] = float(row["weight_pct"])
            ctx["has_recent_8k"] = bool(row.get("latest_8k_date"))
            break

    h19 = _read_json_dict(h19_watchlist_path)
    for item in (h19.get("candidates") or h19.get("watchlist") or []):
        if isinstance(item, dict) and str(item.get("symbol") or "").upper() == sym:
            if item.get("composite") is not None:
                ctx["composite_score"] = float(item["composite"])
            elif item.get("score") is not None:
                ctx["composite_score"] = float(item["score"])
            if item.get("mom") is not None:
                ctx["return_60d"] = float(item["mom"]) * 0.25
            break

    complete_fn = llm_runner
    if mode == "llm" and complete_fn is None:
        client = UnifiedLLMClient(rt_cfg, secrets_path=secrets_path)

        def _live_complete(sys_p: str, usr_p: str) -> dict[str, Any]:
            budget_tokens = max(2400, min(4096, int(rt_cfg.llm_max_tokens) * 2))
            out = client.complete_json(sys_p, usr_p, max_tokens=budget_tokens)
            out["_provider_model"] = f"{rt_cfg.llm_provider}/{rt_cfg.resolved_llm_model()}"
            return out

        complete_fn = _live_complete

    return run_adversarial_ic_debate(
        sym,
        context=ctx,
        mode=mode,
        lang=lang,
        llm_complete_fn=complete_fn,
    )


def run_lab_overfit_request(
    *,
    force_run: bool = False,
    deep_rebuild: bool = False,
    runtime_config_path: Path | None = None,
    report_path: Path | None = None,
    h19_watchlist_path: Path | None = None,
) -> dict[str, Any]:
    from datetime import datetime, timezone

    from quant_system.experimental.overfitting_audit import (
        DEFAULT_CUMULATIVE_TRIALS,
        OVERFITTING_AUDIT_PATH,
        compute_deflated_sharpe_ratio,
        load_or_run_overfitting_audit,
        run_overfitting_audit,
        score_parameter_plateau,
    )
    from quant_system.strategy.dynamic_universe import resolve_active_dynamic_universe

    rt_cfg = load_runtime_config(runtime_config_path)
    eff_report = Path(report_path or OVERFITTING_AUDIT_PATH)

    if deep_rebuild:
        audit = load_or_run_overfitting_audit(
            report_path=eff_report,
            force_run=True,
        )
        dyn = resolve_active_dynamic_universe(
            h19_watchlist_path=h19_watchlist_path,
            force_refresh=True,
        )
    else:
        cached_audit: dict[str, Any] | None = None
        if eff_report.is_file():
            try:
                loaded = json.loads(eff_report.read_text(encoding="utf-8"))
                if (
                    isinstance(loaded, dict)
                    and loaded.get("ok")
                    and isinstance(loaded.get("parameter_plateaus"), list)
                ):
                    cached_audit = loaded
            except (OSError, ValueError):
                cached_audit = None

        if cached_audit is not None:
            audit = dict(cached_audit)
            if force_run:
                comp = audit.get("comparison") if isinstance(audit.get("comparison"), dict) else {}
                dyn_comp = comp.get("causal_dynamic_top20") if isinstance(comp.get("causal_dynamic_top20"), dict) else {}
                prev_dsr = audit.get("deflated_sharpe") if isinstance(audit.get("deflated_sharpe"), dict) else {}
                obs_sharpe = float(dyn_comp.get("sharpe", prev_dsr.get("observed_sharpe", 0.0)))
                audit["deflated_sharpe"] = compute_deflated_sharpe_ratio(
                    obs_sharpe,
                    n_obs=int(prev_dsr.get("n_obs", 1760)),
                    n_trials=int(prev_dsr.get("n_trials", DEFAULT_CUMULATIVE_TRIALS)),
                    trials_sharpe_std=float(prev_dsr.get("trials_sharpe_std", 0.45)),
                    skewness=float(prev_dsr.get("skewness", 0.0)),
                    kurtosis=float(prev_dsr.get("kurtosis", 3.0)),
                )
                recomputed_plateaus: list[dict[str, Any]] = []
                for item in audit.get("parameter_plateaus") or []:
                    if not isinstance(item, dict):
                        continue
                    pts = item.get("points") if isinstance(item.get("points"), list) else []
                    sharpe_vec = [float(pt.get("sharpe", 0.0)) for pt in pts if isinstance(pt, dict)]
                    center_idx = 2 if len(sharpe_vec) >= 3 else 0
                    sc = score_parameter_plateau(sharpe_vec, center_index=center_idx)
                    recomputed_plateaus.append({**item, **sc})
                audit["parameter_plateaus"] = recomputed_plateaus
                if isinstance(audit.get("summary"), dict) and recomputed_plateaus:
                    summary = dict(audit["summary"])
                    summary["avg_plateau_score"] = round(
                        float(np.mean([p["plateau_score"] for p in recomputed_plateaus])),
                        1,
                    )
                    summary["robust_count"] = sum(
                        1 for p in recomputed_plateaus if p.get("status") == "ROBUST_PLATEAU"
                    )
                    summary["fragile_count"] = sum(
                        1 for p in recomputed_plateaus if p.get("status") == "FRAGILE_CLIFF"
                    )
                    summary["total_core_params"] = len(recomputed_plateaus)
                    audit["summary"] = summary
                audit["generated_at"] = datetime.now(timezone.utc).isoformat()
        else:
            # Cold-start / missing cache: fast non-blocking synthetic fallback instead of 20s Parquet grid
            audit = run_overfitting_audit(
                parquet_path=eff_report.parent / "__fast_nonexistent_pre2025__.parquet",
                report_path=eff_report,
                save_report=False,
            )

        dyn = resolve_active_dynamic_universe(
            h19_watchlist_path=h19_watchlist_path,
            force_refresh=False,
        )

    out = dict(audit)
    out["dynamic_universe"] = {
        "enabled": bool(getattr(rt_cfg, "dynamic_universe_enabled", True)),
        "month_key": dyn.get("month_key", ""),
        "selected_symbols": list(dyn.get("selected_symbols") or []),
        "sector_counts": dict(dyn.get("sector_counts") or {}),
        "source": dyn.get("source", ""),
    }
    return out


def build_lab_overview(
    *,
    symbol_gex: str = "SPY",
    runtime_config_path: Path | None = None,
    secrets_path: Path | None = None,
    options_snapshots_dir: Path | None = None,
    paper_ledger_path: Path | None = None,
    risk_radar_path: Path | None = None,
    h19_watchlist_path: Path | None = None,
) -> dict[str, Any]:
    rt_cfg = load_runtime_config(runtime_config_path)
    avail_syms = list_available_gex_symbols(options_snapshots_dir)
    target_sym = str(symbol_gex or (avail_syms[0] if avail_syms else "SPY")).strip().upper()
    default_debate_sym = "NVDA" if "NVDA" in avail_syms else target_sym

    return {
        "ok": True,
        "flags": {
            "exp_black_swan_enabled": bool(rt_cfg.exp_black_swan_enabled),
            "exp_gex_rnd_enabled": bool(rt_cfg.exp_gex_rnd_enabled),
            "exp_ic_debate_enabled": bool(rt_cfg.exp_ic_debate_enabled),
            "exp_rmt_fisher_rao_enabled": bool(rt_cfg.exp_rmt_fisher_rao_enabled),
            "dynamic_universe_enabled": bool(getattr(rt_cfg, "dynamic_universe_enabled", True)),
        },
        "scenarios": list_crisis_scenarios(),
        "available_symbols": avail_syms,
        "stress": run_lab_stress_request(
            {"scenario": "lehman_2008", "n_paths": 800, "horizon_days": 20},
            runtime_config_path=runtime_config_path,
            paper_ledger_path=paper_ledger_path,
            risk_radar_path=risk_radar_path,
        ),
        "gex": run_lab_gex_request(target_sym, options_snapshots_dir=options_snapshots_dir),
        "debate": run_lab_debate_request(
            {"symbol": default_debate_sym, "mode": "heuristic", "lang": rt_cfg.language},
            runtime_config_path=runtime_config_path,
            secrets_path=secrets_path,
            options_snapshots_dir=options_snapshots_dir,
            risk_radar_path=risk_radar_path,
            h19_watchlist_path=h19_watchlist_path,
        ),
        "rmt": compute_lab_rmt_snapshot(
            risk_radar_path=risk_radar_path,
            options_dir=options_snapshots_dir,
        ),
        "overfit": run_lab_overfit_request(
            force_run=False,
            runtime_config_path=runtime_config_path,
            h19_watchlist_path=h19_watchlist_path,
        ),
    }


def _fetch_yahoo_daily_bars(symbol: str, *, days: int = 420, timeout_s: float = 8.0) -> list[Any]:
    """零密钥公开拉取美股日线（仅作为 Schwab 未授权时的只读兜底）。"""
    import urllib.request
    from quant_system.data.bars import Bar

    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?range=2y&interval=1d"
    req = urllib.request.Request(url, headers={"User-Agent": "PrismQuant/1.0"})
    with urllib.request.urlopen(req, timeout=timeout_s) as resp:
        data = json.loads(resp.read().decode("utf-8", errors="replace"))
    chart = ((data.get("chart") or {}).get("result") or [None])[0] or {}
    ts_list = chart.get("timestamp") or []
    quote = (((chart.get("indicators") or {}).get("quote") or [None])[0]) or {}
    opens = quote.get("open") or []
    highs = quote.get("high") or []
    lows = quote.get("low") or []
    closes = quote.get("close") or []
    vols = quote.get("volume") or []
    out: list[Bar] = []
    for i, ts_sec in enumerate(ts_list[-days:]):
        idx = len(ts_list) - min(len(ts_list), days) + i
        if idx >= len(closes):
            break
        c = closes[idx]
        if c is None or c <= 0:
            continue
        o = opens[idx] if idx < len(opens) and opens[idx] is not None else c
        h = highs[idx] if idx < len(highs) and highs[idx] is not None else max(o, c)
        l = lows[idx] if idx < len(lows) and lows[idx] is not None else min(o, c)
        v = vols[idx] if idx < len(vols) and vols[idx] is not None else 0.0
        dt = datetime.fromtimestamp(int(ts_sec), tz=timezone.utc)
        out.append(Bar(symbol=symbol, timestamp=dt, open=float(o), high=float(h), low=float(l), close=float(c), volume=float(v or 0.0)))
    return out


def refresh_manifold_genome_snapshot(
    *,
    runtime_config_path: Path | None = None,
    genome_path: Path | None = None,
    bars_map: dict[str, list[Any]] | None = None,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """策略解耦的只读 CSEvo / 实验数学流形每日刷新服务（不触发任何交易，严格仅使用已收盘日线）。"""
    from quant_system.strategy.alpha_stock_swing import ALPHA_STOCK_UNIVERSE
    from quant_system.data.bars import filter_closed_daily_bars
    from quant_system.experimental.quantum_lab_pipeline import ExperimentalV45Engine
    from quant_system.options.live_vol_signal import LiveVolMonitor
    from quant_system.paths import ALPHA_STATE_PATH

    rt_cfg = load_runtime_config(runtime_config_path) if runtime_config_path is not None else load_runtime_config()
    eff_genome_path = Path(genome_path) if genome_path is not None else (ALPHA_STATE_PATH.parent / "evolved_genome.json")
    eff_now = now_utc or datetime.now(timezone.utc)
    bench_sym = "QQQ"
    exp_mode = str((rt_cfg.strategy_overrides or {}).get("experimental_mode") or "csevo").strip().lower()
    if exp_mode == "off":
        exp_mode = "csevo"

    raw_bars: dict[str, list[Any]] = {}
    source_used = "injected"
    if bars_map is not None:
        raw_bars = dict(bars_map)
    else:
        syms = tuple(dict.fromkeys((*ALPHA_STOCK_UNIVERSE, "QQQ", "SPY")))
        start_dt = eff_now - timedelta(days=420)
        schwab_client = None
        try:
            from quant_system.broker.schwab_client import SchwabClient

            schwab_client = SchwabClient()
        except Exception:  # noqa: BLE001
            schwab_client = None

        source_used = "none"
        for sym in syms:
            fetched: list[Any] = []
            if schwab_client is not None:
                try:
                    fetched = list(schwab_client.daily_bars(sym, start=start_dt, end=eff_now) or [])
                    if fetched:
                        source_used = "schwab_live"
                except Exception:  # noqa: BLE001
                    fetched = []
            if not fetched:
                try:
                    fetched = _fetch_yahoo_daily_bars(sym, days=320, timeout_s=6.0)
                    if fetched and source_used != "schwab_live":
                        source_used = "yahoo_public"
                except Exception:  # noqa: BLE001
                    fetched = []
            if fetched:
                raw_bars[sym] = fetched

    closed_map: dict[str, list[Any]] = {}
    for sym, blist in raw_bars.items():
        cl = filter_closed_daily_bars(blist or [], eff_now, is_crypto=False)
        if len(cl) >= 40:
            closed_map[str(sym).upper()] = cl

    if bench_sym not in closed_map or len(closed_map) < 5:
        return {
            "ok": False,
            "error": "insufficient_closed_daily_bars",
            "symbols_loaded": len(closed_map),
            "source": source_used,
        }

    vix_lvl: float | None = None
    vix_ratio: float | None = None
    try:
        vs = LiveVolMonitor().fetch()
        vix_lvl = vs.vix
        vix_ratio = vs.term_ratio
    except Exception:  # noqa: BLE001
        pass

    eng = ExperimentalV45Engine(experimental_mode=exp_mode)
    tel = eng.compute_live_telemetry(
        closed_map,
        bench_symbol=bench_sym,
        vix_level=vix_lvl,
        vix_term_ratio=vix_ratio,
        state_path=eff_genome_path,
    )
    saved_date = str(tel.get("as_of") or "")
    saved_gen = int(((tel.get("sym_evo") or {}).get("generation")) or 0)
    if eff_genome_path.is_file():
        try:
            gdoc = json.loads(eff_genome_path.read_text(encoding="utf-8"))
            saved_date = str(gdoc.get("last_processed_date") or saved_date)
            saved_gen = int(((gdoc.get("sym_evo") or {}).get("generation")) or saved_gen)
        except Exception:  # noqa: BLE001
            pass
    return {
        "ok": True,
        "source": source_used,
        "symbols_loaded": len(closed_map),
        "last_processed_date": saved_date,
        "generation": saved_gen,
        "experimental_v45": tel,
    }
