"""PrismCore Alpha-X 7×24 独立高频加密模拟/受控执行守护进程（彻底脱离美股日线 TradingRunner）。"""

from __future__ import annotations

import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

from quant_system.paths import crypto_alpha_state_path, crypto_attribution_path
from quant_system.prism_core.alpha_x.execution_fsm import ConvexityExecutionFSM, build_attribution_report
from quant_system.prism_core.alpha_x.feature_bus import fetch_symbol_features
from quant_system.prism_core.alpha_x.regime_router import route_regime_signal
from quant_system.prism_core.exchanges.base import OmniExchangeAdapter
from quant_system.prism_core.exchanges.registry import get_omni_adapter
from quant_system.runtime_config import MICRO_CHALLENGE_UNIVERSE, load_runtime_config


def run_alpha_x_cycle(
    *,
    venue_id: str | None = None,
    symbols: Sequence[str] | None = None,
    capital_usd: float | None = None,
    risk_profile: str | None = None,
    leverage_override: int | None = None,
    runtime_config_path: Path | None = None,
    secrets_path: Path | None = None,
    adapter: OmniExchangeAdapter | None = None,
    state_path: Path | None = None,
    attribution_path: Path | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """执行一轮完整的 Alpha-X 多周期特征抓取 -> 四体制路由 -> 状态机盯市与开平仓闭环。"""
    rt_cfg = load_runtime_config(runtime_config_path)
    vid = str(venue_id or (rt_cfg.venue if rt_cfg.active_domain == "crypto" else "binance")).strip().lower()
    if vid not in {"binance", "bybit", "okx"}:
        vid = "binance"
    prof = str(risk_profile or rt_cfg.crypto_risk_profile or "standard").strip().lower()
    cap = float(capital_usd if capital_usd is not None else rt_cfg.crypto_paper_capital_usd)
    ex = adapter or get_omni_adapter(vid, secrets_path=secrets_path, timeout=float(rt_cfg.api_timeout_seconds))
    ref_now = now or datetime.now(timezone.utc)

    fsm = ConvexityExecutionFSM(
        vid,
        state_path=state_path or crypto_alpha_state_path(vid),
        attribution_path=attribution_path or crypto_attribution_path(vid),
        initial_capital_usd=cap,
        risk_profile=prof,
        breakeven_r=rt_cfg.crypto_breakeven_r,
        trailing_atr_mult=rt_cfg.crypto_trailing_atr_mult,
        maker_only_entry=rt_cfg.crypto_maker_only_entry,
        max_dd_stop_pct=rt_cfg.crypto_live_max_dd_stop_pct,
    )

    if symbols:
        target_syms = [str(s).upper() for s in symbols]
    elif prof == "micro_challenge":
        target_syms = list(MICRO_CHALLENGE_UNIVERSE)
    else:
        target_syms = list(rt_cfg.crypto_universe)[:8]

    # 批量一次拉取元数据与行情缓存减少 API 次数
    ex_info = ex.exchange_info()
    prem_cache = ex.premium_index()
    tik_cache = ex.ticker_24hr()
    meta_cache = ex_info.get("symbols") or {}

    # 确保活跃持仓也在盯市列表中
    for held in list((fsm.state.get("positions") or {}).keys()):
        if held not in target_syms:
            target_syms.append(held)

    marks: dict[str, float] = {}
    atr_pcts: dict[str, float] = {}
    signals_out: list[dict[str, Any]] = []
    candidates = []

    ws_ticks: dict[str, dict[str, Any]] = {}
    if rt_cfg.crypto_ws_fast_mode and adapter is None:
        try:
            from quant_system.prism_core.realtime.ws_stream import get_realtime_feed

            feed = get_realtime_feed(vid, target_syms, auto_start=True)
            if feed is not None:
                ws_ticks = feed.all_snapshots()
        except Exception:  # noqa: BLE001
            ws_ticks = {}

    for sym in target_syms:
        if meta_cache and sym not in meta_cache:
            continue
        try:
            feat = fetch_symbol_features(
                ex,
                sym,
                prem_cache=prem_cache,
                tik_cache=tik_cache,
                meta_cache=meta_cache,
            )
            # 若秒级 WebSocket 盘口流有新鲜 (<15s) 实时推送，使用实时标记价、点差与 15s CVD 覆盖慢 REST
            wt = ws_ticks.get(sym)
            if isinstance(wt, dict) and float(wt.get("mark_price") or 0.0) > 0:
                from dataclasses import replace as _dc_replace

                feat = _dc_replace(
                    feat,
                    mark_price=float(wt["mark_price"]),
                    l2_spread_bps=float(wt["spread_bps"]) if float(wt.get("spread_bps") or 0) > 0 else feat.l2_spread_bps,
                    taker_cvd_ratio=float(wt["cvd_ratio_15s"]) if int(wt.get("trades_15s") or 0) >= 3 else feat.taker_cvd_ratio,
                )
            marks[sym] = feat.mark_price
            atr_pcts[sym] = feat.atr_15m_pct
            sig = route_regime_signal(feat, risk_profile=prof)
            signals_out.append({**sig.to_dict(), "ker_15m": feat.ker_15m, "squeeze_ratio": feat.squeeze_ratio, "l2_imbalance": feat.l2_imbalance, "min_notional_usd": feat.min_notional_usd})
            if sig.action in {"LONG", "SHORT"}:
                candidates.append((sig, feat.min_notional_usd))
        except Exception:  # noqa: BLE001
            continue

    # 先执行已有持仓的强平/止损/1.2R保本/2.2R追踪更新
    step_events = fsm.update_positions(marks, atr_pcts, now=ref_now)

    # 按确信度排序尝试开新仓
    candidates.sort(key=lambda x: (-x[0].conviction, -x[0].expected_rr))
    opened: list[dict[str, Any]] = []
    max_risk = 4.5 if prof == "micro_challenge" else rt_cfg.futures_max_risk_per_trade_pct
    for sig, min_not in candidates:
        res = fsm.try_open_from_signal(
            sig,
            leverage_override=leverage_override or rt_cfg.futures_leverage,
            max_risk_pct=max_risk,
            min_notional_usd=min_not,
            allow_high_leverage_sandbox=rt_cfg.futures_allow_high_leverage_sandbox,
            now=ref_now,
        )
        if res.get("ok"):
            opened.append(res["position"])

    fsm.state["cycles_run"] = int(fsm.state.get("cycles_run") or 0) + 1
    fsm.state["last_signals"] = signals_out[:12]
    fsm.save()
    report = build_attribution_report(fsm.state)
    return {
        "ok": True,
        "venue": vid,
        "exchange_profile": ex.profile.to_dict(),
        "state": fsm.state,
        "attribution": report,
        "step_events": step_events,
        "opened": opened,
    }


def run_crypto_paper_daemon(
    *,
    venue_id: str | None = None,
    capital_usd: float = 55.0,
    risk_profile: str = "micro_challenge",
    interval_seconds: int = 30,
    once: bool = False,
) -> int:
    """7×24 独立运行加密 Alpha-X 连续模拟进化引擎（支持 400 元 ≈ 55 USDT 72 小时追踪）。"""
    rt_cfg = load_runtime_config()
    vid = str(venue_id or (rt_cfg.venue if rt_cfg.active_domain == "crypto" else "binance")).strip().lower()
    if vid not in {"binance", "bybit", "okx"}:
        vid = "binance"
    print(
        f"PrismCore Alpha-X [{vid.upper()}] 7×24 双速秒级加密引擎启动 | "
        f"本金=${capital_usd:.2f} | 画像={risk_profile} | 特征周期={interval_seconds}s | 秒级WS盯市=开启",
        flush=True,
    )
    ws_feed = None
    if not once:
        try:
            from quant_system.prism_core.realtime.ws_stream import get_realtime_feed

            ws_feed = get_realtime_feed(vid, MICRO_CHALLENGE_UNIVERSE, auto_start=True)
        except Exception:  # noqa: BLE001
            ws_feed = None
    while True:
        try:
            res = run_alpha_x_cycle(venue_id=vid, capital_usd=capital_usd, risk_profile=risk_profile)
            st = res["state"]
            att = res["attribution"]
            ws_lat = ws_feed.status().get("avg_latency_ms") if ws_feed else None
            lat_txt = f"WS={ws_lat:.0f}ms" if isinstance(ws_lat, (int, float)) else "REST"
            print(
                f"[{st.get('updated_utc')}] {vid.upper()} ({lat_txt}) 净值=${st.get('equity_usd'):.2f} "
                f"({att.get('total_return_pct'):+.2f}%) | 持仓={len(st.get('positions') or {})} | "
                f"闭环={att.get('closed_trades_count')}笔 胜率={att.get('win_rate_pct')}% | "
                f"费率=${att.get('fees_paid_usd'):.4f}",
                flush=True,
            )
        except KeyboardInterrupt:
            print("Alpha-X 加密模拟引擎已安全停止。", flush=True)
            return 0
        except Exception as err:  # noqa: BLE001
            print(f"[Alpha-X 周期异常] {type(err).__name__}: {err}", flush=True)
        if once:
            return 0
        for _ in range(max(10, int(interval_seconds))):
            time.sleep(1.0)
            if ws_feed is None:
                continue
            try:
                fsm_fast = ConvexityExecutionFSM(
                    vid,
                    state_path=crypto_alpha_state_path(vid),
                    attribution_path=crypto_attribution_path(vid),
                    initial_capital_usd=capital_usd,
                    risk_profile=risk_profile,
                )
                open_pos = fsm_fast.state.get("positions") or {}
                if not open_pos:
                    continue
                snaps = ws_feed.all_snapshots()
                live_marks = {
                    s: float(snaps[s]["mark_price"])
                    for s in open_pos
                    if s in snaps and float(snaps[s].get("mark_price") or 0.0) > 0
                }
                if live_marks:
                    evs = fsm_fast.update_positions(live_marks)
                    if evs:
                        fsm_fast.save()
                        print(f"[WS 1s 快通道触发] {evs}", flush=True)
            except Exception:  # noqa: BLE001
                pass
