"""PrismCore Alpha-X 7×24 独立高频加密模拟/受控执行守护进程（彻底脱离美股日线 TradingRunner）。"""

from __future__ import annotations

import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

from quant_system.paths import (
    KILL_SWITCH_PATH,
    PAPER_LOCK_PATH,
    crypto_alpha_state_path,
    crypto_attribution_path,
)
from quant_system.prism_core.alpha_x.execution_fsm import (
    MAKER_FEE_RATE,
    TAKER_FEE_RATE,
    ConvexityExecutionFSM,
    build_attribution_report,
)
from quant_system.prism_core.alpha_x.feature_bus import fetch_symbol_features
from quant_system.prism_core.alpha_x.regime_router import route_regime_signal
from quant_system.prism_core.exchanges.base import OmniExchangeAdapter
from quant_system.prism_core.exchanges.registry import get_omni_adapter
from quant_system.prism_core.realtime.ws_stream import get_realtime_feed, is_tick_fresh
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
    kill_switch_path: Path | None = None,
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
    kill_active = Path(kill_switch_path or KILL_SWITCH_PATH).exists()
    live_armed = (
        (not kill_active)
        and str(rt_cfg.execution_mode).lower() == "live"
        and bool(rt_cfg.live_auto_trade_enabled)
        and (not bool(rt_cfg.dry_run_orders))
        and ex.has_credentials()
    )
    if live_armed:
        cap = min(cap, float(rt_cfg.futures_live_capital_cap_usd))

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
    funding_rates_pct: dict[str, float] = {}
    signals_out: list[dict[str, Any]] = []
    candidates = []

    ws_ticks: dict[str, dict[str, Any]] = {}
    if rt_cfg.crypto_ws_fast_mode and adapter is None:
        try:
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
            # 仅当秒级 WebSocket 盘口流在 <=15s 新鲜窗口内时覆盖慢 REST，防止断流僵尸价污染
            wt = ws_ticks.get(sym)
            if isinstance(wt, dict) and is_tick_fresh(wt, max_age_ms=15_000):
                from dataclasses import replace as _dc_replace

                feat = _dc_replace(
                    feat,
                    mark_price=float(wt["mark_price"]),
                    l2_spread_bps=float(wt["spread_bps"]) if float(wt.get("spread_bps") or 0) > 0 else feat.l2_spread_bps,
                    taker_cvd_ratio=float(wt["cvd_ratio_15s"]) if int(wt.get("trades_15s") or 0) >= 3 else feat.taker_cvd_ratio,
                )
            marks[sym] = feat.mark_price
            atr_pcts[sym] = feat.atr_15m_pct
            funding_rates_pct[sym] = feat.funding_rate_pct
            sig = route_regime_signal(feat, risk_profile=prof)
            signals_out.append({**sig.to_dict(), "ker_15m": feat.ker_15m, "squeeze_ratio": feat.squeeze_ratio, "l2_imbalance": feat.l2_imbalance, "min_notional_usd": feat.min_notional_usd})
            if sig.action in {"LONG", "SHORT"}:
                candidates.append((sig, feat.min_notional_usd))
        except Exception:  # noqa: BLE001
            continue

    # 先执行已有持仓的 8h 资金费结算/强平/止损/1.2R保本/2.2R追踪更新
    step_events = fsm.update_positions(marks, atr_pcts, funding_rates_pct=funding_rates_pct, now=ref_now)
    fsm.state["last_atr_pcts"] = {k: round(v, 4) for k, v in atr_pcts.items()}

    live_executions: list[dict[str, Any]] = []
    live_errors: list[str] = []
    if live_armed:
        for ev in step_events:
            if ev.get("event") == "CLOSED" and ev.get("reason") != "ISOLATED_LIQUIDATION":
                try:
                    flat_ack = ex.flatten_position(str(ev["symbol"]))
                    live_executions.append({"action": "FLATTEN", "symbol": ev["symbol"], "ack": flat_ack})
                except Exception as l_err:  # noqa: BLE001
                    live_errors.append(f"flatten {ev.get('symbol')}: {type(l_err).__name__}: {l_err}")

    # 按确信度排序尝试开新仓（KILL_SWITCH 激活时强制冻结新开仓）
    candidates.sort(key=lambda x: (-x[0].conviction, -x[0].expected_rr))
    opened: list[dict[str, Any]] = []
    if not kill_active:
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
            if not res.get("ok"):
                continue
            pos = res["position"]
            if live_armed:
                try:
                    ord_ack = ex.place_maker_protected_entry(
                        symbol=str(pos["symbol"]),
                        side=str(pos["side"]),
                        quantity=float(pos["quantity"]),
                        leverage=int(pos["leverage"]),
                        limit_price=float(pos["entry_price"]),
                        stop_price=float(pos["initial_stop_price"]),
                        take_profit_price=float(pos["take_profit_price"]) if float(pos.get("take_profit_price") or 0) > 0 else None,
                    )
                    pos["live_order_synced"] = True
                    live_executions.append({"action": "OPEN_PROTECTED", "symbol": pos["symbol"], "ack": ord_ack})
                except Exception as l_err:  # noqa: BLE001
                    # 实盘拒单/网络失败时立即回滚本地虚拟仓位，保证账本与交易所一致
                    fsm.state.get("positions", {}).pop(sig.symbol, None)
                    fee_rate_in = MAKER_FEE_RATE if rt_cfg.crypto_maker_only_entry else TAKER_FEE_RATE
                    refund_fee = float(pos.get("notional_usd") or 0.0) * fee_rate_in
                    fsm.state["wallet_balance_usd"] = round(float(fsm.state.get("wallet_balance_usd") or 0.0) + refund_fee, 4)
                    fsm.state["fees_paid_usd"] = round(max(0.0, float(fsm.state.get("fees_paid_usd") or 0.0) - refund_fee), 4)
                    fsm.save()
                    live_errors.append(f"open {sig.symbol}: {type(l_err).__name__}: {l_err}")
                    continue
            opened.append(pos)

    fsm.state["cycles_run"] = int(fsm.state.get("cycles_run") or 0) + 1
    fsm.state["execution_mode"] = "live" if live_armed else "paper"
    fsm.state["kill_switch"] = kill_active
    fsm.state["last_signals"] = signals_out[:12]
    fsm.save()
    report = build_attribution_report(fsm.state)
    return {
        "ok": True,
        "venue": vid,
        "execution_mode": "live" if live_armed else "paper",
        "kill_switch": kill_active,
        "exchange_profile": ex.profile.to_dict(),
        "state": fsm.state,
        "attribution": report,
        "step_events": step_events,
        "opened": opened,
        "live_executions": live_executions,
        "live_errors": live_errors,
    }


def run_crypto_paper_daemon(
    *,
    venue_id: str | None = None,
    capital_usd: float | None = None,
    risk_profile: str | None = None,
    interval_seconds: int = 30,
    once: bool = False,
) -> int:
    """7×24 独立运行加密 Alpha-X 连续模拟进化引擎（支持网页切换交易所自动热重载与 1s WS 快通道）。"""
    from quant_system.engine.runner import _acquire_single_instance_lock, _release_single_instance_lock

    pinned_venue = str(venue_id).strip().lower() if venue_id else None
    pinned_capital = float(capital_usd) if capital_usd is not None else None
    pinned_profile = str(risk_profile).strip().lower() if risk_profile else None
    while True:
        rt_cfg = load_runtime_config()
        vid = pinned_venue or str(rt_cfg.venue if rt_cfg.active_domain == "crypto" else "binance").strip().lower()
        if vid not in {"binance", "bybit", "okx"}:
            vid = "binance"
        eff_cap = pinned_capital if pinned_capital is not None else float(rt_cfg.crypto_paper_capital_usd or 10_000.0)
        eff_prof = pinned_profile if pinned_profile is not None else str(rt_cfg.crypto_risk_profile or "standard")

        lock_fh = None
        if not once:
            lock_fh = _acquire_single_instance_lock(PAPER_LOCK_PATH.parent / f"alpha_x_{vid}.lock")
            if lock_fh is None:
                print(f"检测到已有 Alpha-X [{vid.upper()}] 守护进程正在运行，已拒绝重复启动。", flush=True)
                return 2

        print(
            f"PrismCore Alpha-X [{vid.upper()}] 7×24 双速秒级加密引擎启动 | "
            f"本金=${eff_cap:.2f} | 画像={eff_prof} | 特征周期={interval_seconds}s | 秒级WS盯市=开启",
            flush=True,
        )
        ws_feed = None
        if not once and rt_cfg.crypto_ws_fast_mode:
            try:
                ws_feed = get_realtime_feed(vid, MICRO_CHALLENGE_UNIVERSE, auto_start=True)
            except Exception:  # noqa: BLE001
                ws_feed = None

        reload_venue = False
        try:
            while True:
                try:
                    res = run_alpha_x_cycle(venue_id=vid, capital_usd=eff_cap, risk_profile=eff_prof)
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
                for sec_i in range(max(10, int(interval_seconds))):
                    time.sleep(1.0)
                    if pinned_venue is None and (sec_i + 1) % 3 == 0:
                        try:
                            latest_cfg = load_runtime_config()
                            latest_v = str(latest_cfg.venue if latest_cfg.active_domain == "crypto" else vid).strip().lower()
                            if latest_v in {"binance", "bybit", "okx"} and latest_v != vid:
                                print(f"[Alpha-X 热切换] 检测到交易所切换 ({vid} -> {latest_v})，正在切换秒级流与账本…", flush=True)
                                reload_venue = True
                                break
                        except Exception:  # noqa: BLE001
                            pass
                    if ws_feed is None:
                        continue
                    try:
                        cur_rt = load_runtime_config()
                        fsm_fast = ConvexityExecutionFSM(
                            vid,
                            state_path=crypto_alpha_state_path(vid),
                            attribution_path=crypto_attribution_path(vid),
                            initial_capital_usd=eff_cap,
                            risk_profile=eff_prof,
                            breakeven_r=cur_rt.crypto_breakeven_r,
                            trailing_atr_mult=cur_rt.crypto_trailing_atr_mult,
                            maker_only_entry=cur_rt.crypto_maker_only_entry,
                            max_dd_stop_pct=cur_rt.crypto_live_max_dd_stop_pct,
                        )
                        open_pos = fsm_fast.state.get("positions") or {}
                        if not open_pos:
                            continue
                        snaps = ws_feed.all_snapshots()
                        live_marks = {
                            s: float(snaps[s]["mark_price"])
                            for s in open_pos
                            if s in snaps and is_tick_fresh(snaps[s], max_age_ms=15_000)
                        }
                        if live_marks:
                            cached_atrs = fsm_fast.state.get("last_atr_pcts") or {}
                            evs = fsm_fast.update_positions(live_marks, cached_atrs)
                            if evs:
                                print(f"[WS 1s 快通道触发] {evs}", flush=True)
                    except Exception:  # noqa: BLE001
                        pass
                if reload_venue:
                    break
        finally:
            if ws_feed is not None and reload_venue:
                ws_feed.stop()
            _release_single_instance_lock(lock_fh)
        if not reload_venue:
            return 0
