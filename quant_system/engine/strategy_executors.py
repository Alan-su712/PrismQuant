"""波段与高弹性 Alpha 策略执行器（从 TradingRunner 解耦的意图生成模块）。"""

from __future__ import annotations

import inspect
import logging
import math
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Callable

from quant_system.broker.base import Quote
from quant_system.calendar import (
    ET,
    effective_flatten_time,
    effective_us_trading_date,
    is_crypto_symbol,
    is_trading_day,
    us_session_phase,
)
from quant_system.data.bars import Bar, filter_closed_daily_bars
from quant_system.io_utils import atomic_write_json, ensure_utc
from quant_system.options.live_vol_signal import (
    LiveVolMonitor,
    compute_vol_signal,
    vol_signal_to_dict,
)
from quant_system.risk.gate import OrderIntent, us_session_position_scale
from quant_system.strategy import alpha_stock_swing as alpha_stock_swing_mod
from quant_system.strategy.alpha_ml_scorer import (
    fit_causal_ridge_from_bars,
    predict_ml_score_bonus,
)
from quant_system.strategy.alpha_stock_swing import (
    ALPHA_BENCHMARK_SYMBOL,
    AlphaParams,
    IntradayMicrostructure,
    compute_intraday_microstructure,
    compute_normalized_slot_weights,
    compute_stock_snapshot,
    compute_stop_levels,
    evaluate_market_regime,
    evaluate_position_exit,
    rank_alpha_candidates,
)
from quant_system.strategy.registry import STRATEGY_REGISTRY

if TYPE_CHECKING:
    from quant_system.engine.runner import TradingRunner

logger = logging.getLogger(__name__)

# 纯数学无 LLM 策略集合：不依赖 LLM 新闻情绪门控，也不受残留 yellow 黄灯误截半
_PURE_MATH_NO_LLM_STRATEGIES: frozenset[str] = frozenset({
    "pure_math_cta",
    "allweather_hrp_dual_mom",
})
# 防御安全港（defensive_symbol，如 SHY）允许全仓泊车的策略集合
_DEFENSIVE_FULL_CAP_STRATEGIES: frozenset[str] = frozenset({
    "etf_dual_momentum",
    "pure_math_cta",
    "allweather_hrp_dual_mom",
})


def fallback_calm_bull_multiplier(
    regime,
    *,
    vix_level: float | None = None,
    vix_term_ratio: float | None = None,
    allow_margin: bool = False,
    params: AlphaParams | None = None,
) -> float:
    """V3 顺风加速倍数回退实现（与 alpha_stock_swing.compute_calm_bull_multiplier 同契约）。"""
    vr = (
        float(vix_term_ratio)
        if (vix_term_ratio is not None and math.isfinite(float(vix_term_ratio)) and float(vix_term_ratio) > 0.0)
        else 0.92
    )
    vx = (
        float(vix_level)
        if (vix_level is not None and math.isfinite(float(vix_level)) and float(vix_level) > 0.0)
        else 20.0
    )
    back_th = float(getattr(params, "vix_backwardation_th", 1.06)) if params is not None else 1.06
    back_mult = float(getattr(params, "vix_backwardation_mult", 0.78)) if params is not None else 0.78
    if vr >= back_th:
        return round(back_mult, 4)
    sma200 = float(getattr(regime, "sma200", 0.0))
    above_200 = (sma200 <= 0.0) or (float(regime.bench_price) >= sma200)
    calm_lev = float(getattr(params, "calm_bull_leverage", 1.35)) if params is not None else 1.35
    vix_max = float(getattr(params, "calm_bull_vix_max", 22.0)) if params is not None else 22.0
    vr_max = float(getattr(params, "calm_bull_vr_max", 0.96)) if params is not None else 0.96
    if (
        allow_margin
        and calm_lev > 1.0
        and regime.state == "BULL_OFFENSE"
        and above_200
        and vx <= vix_max
        and vr < vr_max
    ):
        return round(calm_lev, 4)
    return 1.0


def execute_alpha_swing_intents(
    runner: TradingRunner,
    now: datetime,
    quotes: dict[str, Quote],
    positions: dict,
    open_orders: list,
    cash: float,
    stopped_out: set[str],
    llm_lights: dict[str, str],
    llm_fresh: bool = True,
    *,
    slot_weights_fn: Callable = compute_normalized_slot_weights,
) -> tuple[list[tuple[OrderIntent, bool]], list[tuple[float, OrderIntent]], dict[str, dict]]:
    """高弹性美股 20 股波段择时 V2/V3/V4.5 主逻辑。"""
    from quant_system.runtime_config import build_alpha_params

    s = runner.settings
    params = build_alpha_params(
        s.max_positions,
        getattr(runner, "alpha_overrides", None),
        mode=runner.mode,
    )
    et_now = now.astimezone(ET)
    today_et = et_now.strftime("%Y-%m-%d")

    spec = STRATEGY_REGISTRY.get(s.strategy_mode)
    history_days = spec.history_days if spec and spec.history_days > 0 else 760
    eval_universe = tuple(dict.fromkeys([*s.universe, *(sym for sym, p in positions.items() if p.quantity > 1e-6)]))
    bench_sym = "BTCUSDT" if any(is_crypto_symbol(sym) for sym in eval_universe) else ALPHA_BENCHMARK_SYMBOL
    all_syms = list(dict.fromkeys((*eval_universe, bench_sym)))
    bars_map = runner._load_daily_bars_cached(all_syms, now, today_et, history_days)

    # V2.1 波动率与期权期限结构风控盾牌
    if runner._vol_monitor is None:
        runner._vol_monitor = LiveVolMonitor(allow_network=(type(runner.market).__name__ == "SchwabClient"))
    vol_sig = compute_vol_signal(None, None, None, as_of=today_et, source="default")
    try:
        vol_sig = runner._vol_monitor.get_signal(now)
    except Exception:  # noqa: BLE001
        pass
    runner._last_vol_signal = vol_signal_to_dict(vol_sig)
    eff_vix_ratio = float(vol_sig.term_ratio) if (vol_sig.term_ratio and vol_sig.term_ratio > 0) else 0.92

    # V2.2 每日一次严格因果 Walk-Forward Ridge ML 拟合（仅使用 t + 10 < N 历史样本）
    if runner._ml_model_day != today_et and bars_map.get(bench_sym):
        runner._ml_model_day = today_et
        try:
            vix_hist_map = runner._vol_monitor.vix_ratio_by_day(today_et)
        except Exception:  # noqa: BLE001
            vix_hist_map = {}
        try:
            runner._ml_model = fit_causal_ridge_from_bars(
                bars_map,
                s.universe,
                bench_symbol=bench_sym,
                vix_ratio_by_day=vix_hist_map,
                as_of=now,
            )
        except Exception:  # noqa: BLE001
            runner._ml_model = None
        if runner._ml_model is not None:
            runner._last_ml_info = {
                "mode": "shadow",
                "fitted": bool(runner._ml_model.fitted),
                "n_samples": int(runner._ml_model.n_samples),
                "as_of_day": runner._ml_model.as_of_day,
                "train_ic": float(runner._ml_model.train_ic),
            }
        else:
            runner._last_ml_info = {
                "mode": "shadow",
                "fitted": False,
                "n_samples": 0,
                "as_of_day": today_et,
                "train_ic": 0.0,
            }

    # 读取并更新持仓最高价水位线与日内开盘/高点
    state = runner._read_alpha_state()
    pos_meta: dict[str, dict] = dict(state.get("positions") or {})
    day_meta: dict[str, dict] = dict(state.get("intraday") or {})
    if state.get("day") != today_et:
        day_meta = {}
    for sym in eval_universe:
        q = quotes.get(sym)
        if q is None or q.mid <= 0:
            continue
        rec = day_meta.get(sym)
        if rec is None:
            day_meta[sym] = {"open": q.mid, "high": q.mid}
        else:
            rec["high"] = max(float(rec.get("high") or q.mid), q.mid)

    bench_q = quotes.get(bench_sym)
    regime_kwargs: dict = {
        "live_price": bench_q.mid if (bench_q and bench_q.mid > 0) else None,
        "params": params,
    }
    if "vix_level" in inspect.signature(evaluate_market_regime).parameters:
        regime_kwargs["vix_level"] = vol_sig.vix
    regime = evaluate_market_regime(
        bars_map.get(bench_sym) or [],
        **regime_kwargs,
    )

    # V3 模拟盘专属顺风 1.35x 加速 / 期限倒挂 0.78x 防卫（实盘永久锁死 allow_margin=False）
    allow_margin = (
        runner.mode == "paper"
        and s.mode == "paper"
        and bool(getattr(s, "paper_calm_bull_margin_enabled", False))
    )
    mult_fn = getattr(alpha_stock_swing_mod, "compute_calm_bull_multiplier", fallback_calm_bull_multiplier)
    target_gross_mult = float(
        mult_fn(
            regime,
            vix_level=vol_sig.vix,
            vix_term_ratio=vol_sig.term_ratio,
            allow_margin=allow_margin,
            params=params,
        )
    )
    max_cfg_lev = max(1.0, float(getattr(s, "paper_max_gross_leverage", 1.0)))
    exp_engine = None
    exp_last_di = -1
    exp_lcb_by_sym: dict[str, float] = {}

    if allow_margin and target_gross_mult > max_cfg_lev:
        target_gross_mult = max_cfg_lev
    if not allow_margin and target_gross_mult > 1.0:
        target_gross_mult = 1.0
    if hasattr(runner.broker, "set_max_gross_leverage"):
        runner.broker.set_max_gross_leverage(max(1.0, target_gross_mult) if allow_margin else 1.0)

    snapshots = {}
    ml_meta_by_sym: dict[str, tuple[float, float]] = {}
    for sym in eval_universe:
        q = quotes.get(sym)
        live_px = q.mid if (q and q.mid > 0) else None
        intra_open = (day_meta.get(sym) or {}).get("open")
        base_snap = compute_stock_snapshot(
            sym,
            bars_map.get(sym) or [],
            regime,
            live_price=live_px,
            intraday_open=intra_open,
            params=params,
        )
        if base_snap is None:
            continue
        ml_pred, ml_shadow_bonus = 0.0, 0.0
        if runner._ml_model is not None and runner._ml_model.fitted:
            ml_pred, ml_shadow_bonus = predict_ml_score_bonus(
                runner._ml_model,
                base_snap,
                regime,
                vix_term_ratio=eff_vix_ratio,
            )
        snapshots[sym] = base_snap
        ml_meta_by_sym[sym] = (ml_pred, ml_shadow_bonus)

    base_snapshots = dict(snapshots)
    if exp_engine is not None and exp_last_di >= 0 and snapshots:
        try:
            adj_snaps, exp_lcb_by_sym = exp_engine.score_snapshots_online(
                snapshots,
                di=exp_last_di,
            )
            snapshots = adj_snaps
        except Exception as exp_err:  # noqa: BLE001
            logger.warning("V4.5 在线评分调制异常，回退 V3 基础分：%s", exp_err)
            exp_engine = None
            snapshots = base_snapshots

    held = {sym: p for sym, p in positions.items() if p.quantity > 1e-6}
    open_sell = {o.symbol for o in open_orders if o.side == "SELL"}
    open_buy = {o.symbol for o in open_orders if o.side == "BUY"}

    # 仅清理既未持仓也无未成交买单的旧水位线
    for old_sym in list(pos_meta.keys()):
        if old_sym not in held and old_sym not in open_buy:
            pos_meta.pop(old_sym, None)
    for sym, pos in held.items():
        q = quotes.get(sym)
        cur_px = q.mid if (q and q.mid > 0) else pos.avg_price
        meta = pos_meta.get(sym)
        if meta is None:
            meta = {
                "high_water_mark": max(pos.avg_price, cur_px),
                "entry_mode": "TREND_LEADER",
                "entry_day": today_et,
            }
            pos_meta[sym] = meta
        else:
            meta["high_water_mark"] = max(float(meta.get("high_water_mark") or pos.avg_price), pos.avg_price, cur_px)

    # 已持仓旧池标的不参与新开仓打分排队，但完整保留退出信号评估
    cand_pool_snaps = {k: v for k, v in snapshots.items() if k in set(s.universe)}
    cands_prelim = rank_alpha_candidates(
        cand_pool_snaps, held_symbols=set(held) | open_buy, stopped_out=stopped_out, llm_lights=llm_lights
    )
    # V2.3 轻量级 1 分钟盘中微结构分析（仅聚焦持仓 + 前 5 候选，最多 8 只，失败绝不阻断主循环）
    micro_map: dict[str, IntradayMicrostructure] = {}
    if hasattr(runner.market, "minute_bars"):
        focus_syms = list(dict.fromkeys([*held.keys(), *[c.symbol for c in cands_prelim[:5]]]))[:8]
        session_open_dt = datetime(et_now.year, et_now.month, et_now.day, 9, 30, tzinfo=ET)
        for sym in focus_syms:
            try:
                existing_today = [
                    b for b in runner.bar_store.closed_bars(sym, now)
                    if b.timestamp.astimezone(ET).date() == et_now.date()
                ]
                m_start = (now - timedelta(minutes=15)) if len(existing_today) >= 5 else session_open_dt
                if m_start > now:
                    m_start = now - timedelta(minutes=15)
                mbars = runner.market.minute_bars(sym, m_start, now)
                if mbars:
                    runner.bar_store.update(sym, mbars, now)
                closed_m = runner.bar_store.closed_bars(sym, now)
                q = quotes.get(sym)
                live_px = q.mid if (q and q.mid > 0) else None
                micro = compute_intraday_microstructure(closed_m, live_px)
                if micro is not None:
                    micro_map[sym] = micro
            except Exception:  # noqa: BLE001
                continue

    exits: list[tuple[OrderIntent, bool]] = []
    entries: list[tuple[float, OrderIntent]] = []
    signals: dict[str, dict] = {}
    exiting_syms: set[str] = set()

    # 1. 出场最高优先级（每 60 秒实时检查，绝不受 AI 红灯拦截）
    for sym, pos in held.items():
        q = quotes.get(sym)
        snap = snapshots.get(sym)
        meta = pos_meta[sym]
        hwm = float(meta.get("high_water_mark") or pos.avg_price)
        day_hi = float((day_meta.get(sym) or {}).get("high") or hwm)
        bid_px = q.bid if (q and q.bid > 0) else (q.mid if q else pos.avg_price)
        ai_light = llm_lights.get(sym, "green")
        micro = micro_map.get(sym)

        dec = evaluate_position_exit(
            entry_price=pos.avg_price,
            high_water_mark=hwm,
            intraday_high=day_hi,
            bid_price=bid_px,
            snap=snap,
            entry_mode=str(meta.get("entry_mode") or "TREND_LEADER"),
            regime=regime,
            ai_light=ai_light,
            params=params,
            micro=micro,
        )
        ml_pred, ml_shadow_bonus = ml_meta_by_sym.get(sym, (0.0, 0.0))
        signals[sym] = {
            "action": "SELL" if dec.should_exit else "HOLD",
            "score": snap.score if snap else 50.0,
            "entry_mode": "HOLDING",
            "reason": dec.reason if dec.should_exit else (
                f"持仓追踪（高点 ${hwm:.2f}，止损 ${dec.hard_stop_price:.2f}"
                + (f"，移动止盈 ${dec.trailing_stop_price:.2f}" if dec.trailing_stop_price else "")
                + (f"，VWAP ${micro.vwap:.2f}" if micro is not None else "")
                + "）"
            ),
            "stop_price": dec.hard_stop_price,
            "trailing_stop": dec.trailing_stop_price,
            "high_water_mark": round(hwm, 2),
            "regime": regime.state,
            "ml_bonus": 0.0,
            "ml_shadow_bonus": ml_shadow_bonus,
            "ml_pred": ml_pred,
            "vwap": micro.vwap if micro is not None else None,
        }
        if dec.should_exit and sym not in open_sell:
            exiting_syms.add(sym)
            exits.append((
                OrderIntent(symbol=sym, side="SELL", quote=q, desired_quantity=pos.quantity, reason=dec.reason),
                dec.stopped_out,
            ))
            runner.journal.record(
                "signal", {"symbol": sym, "action": "SELL", "exit_type": dec.exit_type, "reason": dec.reason}, now=now
            )

    # 2. 为未持仓标的写入实时打分与理由（供看板排序展示）
    for sym in s.universe:
        if sym in signals:
            continue
        snap = snapshots.get(sym)
        if snap is None:
            signals[sym] = {"action": "HOLD", "score": 0.0, "entry_mode": "WATCH", "reason": "日线数据不足", "regime": regime.state}
            continue
        ml_pred, ml_shadow_bonus = ml_meta_by_sym.get(sym, (0.0, 0.0))
        micro = micro_map.get(sym)
        signals[sym] = {
            "action": "HOLD",
            "score": snap.score,
            "entry_mode": snap.entry_mode,
            "reason": snap.reason,
            "regime": regime.state,
            "ml_bonus": 0.0,
            "ml_shadow_bonus": ml_shadow_bonus,
            "ml_pred": ml_pred,
            "vwap": micro.vwap if micro is not None else None,
        }

    raw_cash = float(runner.broker.cash())
    held_mv = sum(
        p.quantity * (quotes[sym].mid if sym in quotes and quotes[sym].mid > 0 else p.avg_price)
        for sym, p in held.items()
    )
    equity = raw_cash + held_mv
    open_buy_notional = sum(
        float(o.quantity) * float(o.limit_price)
        for o in open_orders
        if o.side == "BUY"
    )

    # 2.5 自动降杠杆减仓（DELEVERAGE_TRIM）
    pending_exit = bool(exiting_syms) or bool(open_sell)
    if equity > 0.0 and held_mv > equity * target_gross_mult * 1.03:
        target_mv = equity * target_gross_mult
        trimmable = {
            sym: pos for sym, pos in held.items()
            if sym not in exiting_syms and sym not in open_sell
        }
        trimmable_mv = sum(
            pos.quantity * (quotes[sym].mid if sym in quotes and quotes[sym].mid > 0 else pos.avg_price)
            for sym, pos in trimmable.items()
        )
        if trimmable and trimmable_mv > target_mv * 1.03:
            trim_frac = min(0.95, max(0.0, (trimmable_mv - target_mv) / trimmable_mv))
            for sym, pos in trimmable.items():
                q_t = quotes.get(sym)
                trim_qty = round(pos.quantity * trim_frac, s.qty_decimals)
                mark_px = (
                    q_t.bid
                    if (q_t and q_t.bid > 0)
                    else (q_t.mid if (q_t and q_t.mid > 0) else pos.avg_price)
                )
                if trim_qty <= 0 or trim_qty * mark_px < s.min_order_notional_usd:
                    continue
                trim_reason = (
                    f"自动降杠杆减仓：当前总仓位 {held_mv / equity:.2f}× > 目标 {target_gross_mult:.2f}×，减仓 {trim_frac:.0%}"
                )
                exits.append((
                    OrderIntent(
                        symbol=sym,
                        side="SELL",
                        quote=q_t,
                        desired_quantity=trim_qty,
                        sell_quantity=trim_qty,
                        reason=trim_reason,
                    ),
                    False,
                ))
                if sym in signals:
                    signals[sym]["action"] = "SELL"
                    signals[sym]["reason"] = trim_reason
                pending_exit = True
                runner.journal.record(
                    "signal",
                    {
                        "symbol": sym,
                        "action": "SELL",
                        "exit_type": "DELEVERAGE_TRIM",
                        "trim_frac": round(trim_frac, 4),
                        "target_gross_mult": target_gross_mult,
                        "reason": trim_reason,
                    },
                    now=now,
                )

    # 3. 强弱轮动换仓
    ranked_all = sorted(snapshots.values(), key=lambda x: (-x.score, x.symbol))
    rank_of = {item.symbol: i + 1 for i, item in enumerate(ranked_all)}
    rot_cutoff = max(params.rotate_rank_cutoff, int(round(len(ranked_all) * params.rotate_rank_pct)))
    cands = cands_prelim
    if (
        not pending_exit
        and regime.state != "BEAR_CRASH"
        and regime.max_positions > 0
        and len(held) >= regime.max_positions
        and cands
        and (not s.llm_required or llm_fresh)
    ):
        top_cand = cands[0]
        weakest_sym = None
        weakest_score = 999.0
        for sym, pos in held.items():
            meta = pos_meta[sym]
            entry_day = str(meta.get("entry_day") or today_et)
            try:
                days_held = (et_now.date() - datetime.fromisoformat(entry_day).date()).days
            except ValueError:
                days_held = 0
            snap_h = snapshots.get(sym)
            sc_h = snap_h.score if snap_h else 50.0
            if days_held >= params.min_hold_days_for_rotate and rank_of.get(sym, 99) > rot_cutoff:
                if sc_h < weakest_score:
                    weakest_score = sc_h
                    weakest_sym = sym
        if weakest_sym is not None and (top_cand.score - weakest_score) >= params.rotate_min_score_gap:
            q_w = quotes.get(weakest_sym)
            reason_rot = f"强弱轮动换仓：得分 {weakest_score:.0f} 落后新龙头 {top_cand.symbol}({top_cand.score:.0f})"
            exits.append((
                OrderIntent(symbol=weakest_sym, side="SELL", quote=q_w, desired_quantity=held[weakest_sym].quantity, reason=reason_rot),
                False,
            ))
            signals[weakest_sym]["action"] = "SELL"
            signals[weakest_sym]["reason"] = reason_rot
            pending_exit = True
            runner.journal.record(
                "signal", {"symbol": weakest_sym, "action": "SELL", "exit_type": "ROTATE_OUT", "reason": reason_rot}, now=now
            )

    # 4. 入场狙击
    slots_used = len(held) + len(open_buy - set(held))
    open_slots = max(0, regime.max_positions - slots_used)
    if not pending_exit and open_slots > 0 and cands and (not s.llm_required or llm_fresh):
        held_ratio = held_mv / max(equity, 1.0)
        buyable_cands = []
        for cand in cands:
            if len(buyable_cands) >= open_slots:
                break
            sym = cand.symbol
            light = llm_lights.get(sym, "missing")
            if s.llm_required and light not in {"green", "yellow"}:
                continue
            q = quotes.get(sym)
            if q is None or q.ask <= 0:
                continue
            micro_c = micro_map.get(sym)
            if cand.entry_mode == "DIP_REVERSAL" and micro_c is not None:
                if q.ask < micro_c.vwap * 0.995 and micro_c.bounce_from_low < 0.005:
                    signals[sym]["reason"] = str(signals[sym].get("reason") or "") + "｜盘中仍破VWAP待企稳"
                    continue
            buyable_cands.append(cand)

        norm_weights: dict[str, float] = {}
        if exp_engine is not None and exp_last_di >= 0 and buyable_cands:
            try:
                norm_weights = exp_engine.allocate_for_candidates(
                    buyable_cands,
                    base_snapshots=base_snapshots,
                    adjusted_snapshots=snapshots,
                    regime=regime,
                    held_weight_ratio=held_ratio,
                    vol_size_mult=target_gross_mult,
                    params=params,
                    di=exp_last_di,
                    lcb_by_sym=exp_lcb_by_sym,
                )
            except Exception as exp_err:  # noqa: BLE001
                logger.warning("V4.5 WDRO/CSEvo 配权异常，回退 V3 规则配权：%s", exp_err)
                norm_weights = {}
        if not norm_weights:
            norm_weights = slot_weights_fn(
                buyable_cands,
                regime=regime,
                held_weight_ratio=held_ratio,
                vol_size_mult=target_gross_mult,
                params=params,
            )
        use_margin_bp = bool(allow_margin and target_gross_mult > 1.0 + 1e-9)
        rem_bp = (
            max(0.0, equity * target_gross_mult - held_mv - open_buy_notional)
            if use_margin_bp
            else max(0.0, float(cash))
        )
        base_eq = equity if equity > 0 else s.capital_usd
        for cand in buyable_cands:
            sym = cand.symbol
            slot_w = norm_weights.get(sym, 0.0)
            if slot_w <= 0.0:
                continue
            light = llm_lights.get(sym, "missing")
            q = quotes[sym]
            micro_c = micro_map.get(sym)
            llm_active = bool(s.llm_required) and s.strategy_mode not in _PURE_MATH_NO_LLM_STRATEGIES
            size_mult = 0.5 if (llm_active and light == "yellow") else 1.0
            if use_margin_bp:
                margin_eq = max(equity, s.capital_usd)
                cap = margin_eq * s.max_position_pct * max(1.0, target_gross_mult) * size_mult
                eff_max_order = max(
                    s.max_order_notional_usd,
                    margin_eq * s.max_position_pct * max(1.0, target_gross_mult),
                )
            else:
                cap = base_eq * s.max_position_pct * size_mult
                eff_max_order = s.max_order_notional_usd
            desired = min(equity * slot_w * size_mult, cap, eff_max_order, rem_bp)
            desired = math.floor(desired * 100 + 1e-9) / 100
            if desired < s.min_order_notional_usd:
                continue
            rem_bp -= desired
            mode_cn = "抄底反转" if cand.entry_mode == "DIP_REVERSAL" else "强势龙头"
            buy_reason = f"[{mode_cn} {cand.score:.0f}分｜权重{slot_w:.0%}] {cand.reason}"
            sym_bars = bars_map.get(sym) or []
            ref_px = float(sym_bars[-1].close) if (sym_bars and float(sym_bars[-1].close) > 0) else None
            entries.append((
                cand.score,
                OrderIntent(
                    symbol=sym,
                    side="BUY",
                    quote=q,
                    desired_notional=desired,
                    reason=buy_reason,
                    reference_price=ref_px,
                ),
            ))
            hard_st, _ = compute_stop_levels(q.ask, q.ask, cand.atr14, params=params)
            ml_pred, ml_shadow_bonus = ml_meta_by_sym.get(sym, (0.0, 0.0))
            signals[sym] = {
                "action": "BUY",
                "score": cand.score,
                "entry_mode": cand.entry_mode,
                "reason": buy_reason,
                "stop_price": hard_st,
                "trailing_stop": None,
                "regime": regime.state,
                "ml_bonus": 0.0,
                "ml_shadow_bonus": ml_shadow_bonus,
                "ml_pred": ml_pred,
                "target_weight": slot_w,
                "vwap": micro_c.vwap if micro_c is not None else None,
            }
            pos_meta[sym] = {
                "high_water_mark": q.ask,
                "entry_mode": cand.entry_mode,
                "entry_day": today_et,
            }
            runner.journal.record(
                "signal", {"symbol": sym, "action": "BUY", "mode": cand.entry_mode, "score": cand.score, "reason": buy_reason}, now=now
            )

    calm_bull_turbo = {
        "enabled": allow_margin,
        "target_gross_mult": target_gross_mult,
        "actual_gross_ratio": round(held_mv / max(equity, 1.0), 4),
        "vix": vol_sig.vix,
        "term_ratio": vol_sig.term_ratio,
        "margin_borrowed_usd": round(max(0.0, -raw_cash), 2),
        "margin_interest_paid": (
            round(runner.broker.margin_interest_paid(), 2)
            if hasattr(runner.broker, "margin_interest_paid")
            else 0.0
        ),
        "label": (
            "1.35× 顺风加速"
            if target_gross_mult > 1.01
            else ("0.78× 期限防卫" if target_gross_mult < 0.99 else "1.00× 标准满仓")
        ),
    }
    runner._last_calm_bull_turbo = calm_bull_turbo

    try:
        atomic_write_json(
            runner.alpha_state_path,
            {
                "day": today_et,
                "regime": regime.state,
                "regime_reason": regime.reason,
                "positions": pos_meta,
                "intraday": day_meta,
                "vol_signal": runner._last_vol_signal,
                "ml_model": runner._last_ml_info,
                "calm_bull_turbo": calm_bull_turbo,
                "experimental_v45": runner._last_experimental_v45 or None,
                "updated_at": now.isoformat(),
            },
        )
    except OSError as err:
        logger.warning("写入 alpha_state 失败：%s", err)
    return exits, entries, signals


def compute_swing_targets(runner: TradingRunner, now: datetime, today_et: str, held: dict) -> dict[str, float]:
    """缓存当日有效日线和目标，资料不齐的标的允许当天补取。"""
    s = runner.settings
    if s.strategy_mode == "core_index":
        n = len(s.universe)
        return {sym: 1.0 / n for sym in s.universe} if n > 0 else {}
    strict = s.strategy_mode in _PURE_MATH_NO_LLM_STRATEGIES
    if strict and any(sym not in s.universe for sym in held):
        return {}
    if runner._cache_day != today_et:
        runner._daily_bars_cache.clear()
        runner._target_cache.clear()
        runner._cache_day = today_et
    cache_key = f"{today_et}/{s.strategy_mode}" if strict else today_et
    if cache_key in runner._target_cache:
        return runner._target_cache[cache_key]
    spec = STRATEGY_REGISTRY.get(s.strategy_mode)
    history_days = spec.history_days if spec and spec.history_days > 0 else 430
    bars_by_symbol: dict[str, list[Bar]] = {}
    for sym in s.universe:
        key = (sym, today_et)
        if key not in runner._daily_bars_cache:
            try:
                raw = runner.market.daily_bars(sym, now - timedelta(days=history_days), now)
                closed = filter_closed_daily_bars(raw, now, is_crypto=is_crypto_symbol(sym))
                if closed:
                    runner._daily_bars_cache[key] = closed
            except Exception as err:  # noqa: BLE001
                logger.warning("拉取 %s 日线失败，置空跳过以防中断整轮调仓：%s", sym, err)
        bars_by_symbol[sym] = runner._daily_bars_cache.get(key, [])
    if spec is None or spec.target_fn is None:
        return {}
    if strict:
        from quant_system.research_os.cross_sectional import _can_trade_bar

        # 全池一起漏掉最后一日时，仅比较各自末柱无法发现滞后。
        expected = effective_us_trading_date(now) - timedelta(days=1)
        while not is_trading_day(expected):
            expected -= timedelta(days=1)
        # 两个引擎分别要求至少 140 和 60 根日线。短响应不能占住整天的缓存。
        min_bars = 140 if s.strategy_mode == "pure_math_cta" else 60
        incomplete = False
        for sym, seq in bars_by_symbol.items():
            last = seq[-1] if seq else None
            if (len(seq) < min_bars or any(bar.symbol != sym for bar in seq)
                    or ensure_utc(last.timestamp).astimezone(ET).date() != expected
                    or not _can_trade_bar(vars(last))):
                # 同日后续周期允许重新获取补齐的日线，不能缓存错误权重。
                runner._daily_bars_cache.pop((sym, today_et), None)
                incomplete = True
        if incomplete:
            return {}
    weights = spec.target_fn(bars_by_symbol, list(held))
    if strict and (not weights or not weights.keys() <= bars_by_symbol.keys()
                   or not all(math.isfinite(w) and 0 < w <= 1 for w in weights.values())
                   or sum(weights.values()) > 1.000001):
        return {}
    if weights:
        runner._target_cache[cache_key] = weights
    return weights


def _populate_swing_universe_signals(
    runner: TradingRunner,
    signals: dict[str, dict],
    *,
    today_et: str,
    target: dict[str, float],
    held: dict,
    quotes: dict[str, Quote],
    equity: float,
    us_phase: str,
    session_scale: float,
    rebalance_done: bool,
) -> None:
    """为波段/纯数学 CTA 全股票池填充实时量化评分、持仓状态与未入选依据，消除持有期信号雷达空白。"""
    s = runner.settings
    bars_cache = getattr(runner, "_daily_bars_cache", {}) or {}
    all_syms = list(dict.fromkeys((*held.keys(), *target.keys(), *s.universe)))
    target_names = [f"{k} {v:.0%}" for k, v in sorted(target.items(), key=lambda kv: (-kv[1], kv[0]))]
    target_summary = " / ".join(target_names[:4])

    def _mom20_pct(sym: str) -> float | None:
        bars = bars_cache.get((sym, today_et))
        if not bars or len(bars) < 21:
            return None
        c0 = float(bars[-21].close)
        c1 = float(bars[-1].close)
        if c0 <= 0 or c1 <= 0:
            return None
        return (c1 / c0 - 1.0) * 100.0

    for sym in all_syms:
        tgt_w = float(target.get(sym, 0.0) or 0.0)
        mom20 = _mom20_pct(sym)
        mom_txt = f"20D {mom20:+.1f}%" if mom20 is not None else ""
        if sym in signals:
            existing = signals[sym]
            if "score" not in existing:
                base_sc = 75.0 + tgt_w * 20.0 if existing.get("action") == "BUY" else 20.0
                existing["score"] = round(min(99.0, max(5.0, base_sc)), 1)
            if "entry_mode" not in existing:
                existing["entry_mode"] = "TREND_LEADER" if existing.get("action") == "BUY" else "HOLDING"
            continue

        if sym in held:
            pos = held[sym]
            px = quotes[sym].mid if (sym in quotes and quotes[sym].mid > 0) else pos.avg_price
            cur_mv = pos.quantity * px
            cur_w = (cur_mv / equity) if equity > 0 else 0.0
            eff_w = tgt_w * session_scale
            if tgt_w > 0 and session_scale < 1.0 - 1e-6 and (tgt_w - cur_w) > 0.05:
                r_txt = (
                    f"持仓追踪 · 当前 {cur_w:.0%} / 目标 {tgt_w:.0%}"
                    f"（{us_phase} {session_scale:.0%} 流动性折减已建底仓，待常规盘补齐）"
                )
            elif tgt_w > 0:
                done_tag = "本期调仓已完成" if rebalance_done else "目标仓位跟踪中"
                r_txt = f"持仓追踪 · 当前 {cur_w:.0%} / 目标 {tgt_w:.0%}（{done_tag}）"
            else:
                r_txt = f"持仓追踪 · 当前 {cur_w:.0%}（止损防线 -{s.intraday_stop_loss_pct:.0%}）"
            if mom_txt:
                r_txt = f"{r_txt} · {mom_txt}"
            score = round(min(98.0, max(60.0, 62.0 + max(tgt_w, cur_w) * 34.0)), 1)
            signals[sym] = {
                "action": "HOLD",
                "entry_mode": "HOLDING",
                "score": score,
                "target_weight": round(tgt_w, 4),
                "current_weight": round(cur_w, 4),
                "effective_target_weight": round(eff_w, 4),
                "reason": r_txt,
            }
        elif tgt_w > 0:
            eff_w = tgt_w * session_scale
            score = round(min(96.0, 60.0 + tgt_w * 32.0), 1)
            r_txt = f"入选目标池 {tgt_w:.0%}" + (f"（当前时段折减目标 {eff_w:.0%}）" if session_scale < 1.0 - 1e-6 else "")
            if mom_txt:
                r_txt = f"{r_txt} · {mom_txt}"
            signals[sym] = {
                "action": "HOLD",
                "entry_mode": "TREND_LEADER",
                "score": score,
                "target_weight": round(tgt_w, 4),
                "reason": r_txt,
            }
        else:
            raw_sc = 35.0 + (mom20 * 1.2 if mom20 is not None else 0.0)
            score = round(min(58.0, max(10.0, raw_sc)), 1)
            parts = [p for p in (mom_txt, f"未入选本期目标池（当前配置：{target_summary}）" if target_summary else "动量/风控观察中") if p]
            signals[sym] = {
                "action": "HOLD",
                "entry_mode": "WATCH",
                "score": score,
                "target_weight": 0.0,
                "reason": " · ".join(parts),
            }


def execute_swing_intents(
    runner: TradingRunner,
    now: datetime,
    quotes: dict[str, Quote],
    positions: dict,
    open_orders: list,
    cash: float,
    stopped_out: set[str],
    llm_lights: dict[str, str],
    llm_fresh: bool = True,
) -> tuple[list[tuple[OrderIntent, bool]], list[tuple[float, OrderIntent]], dict[str, dict]]:
    """双速引擎：快层每 60 秒盯盘止损；慢层按月用已收盘日线调仓（支持差额补仓与剩余现金递减）。"""
    s = runner.settings
    exits: list[tuple[OrderIntent, bool]] = []
    entries: list[tuple[float, OrderIntent]] = []
    signals: dict[str, dict] = {}
    et_now = now.astimezone(ET)
    is_crypto_universe = any(is_crypto_symbol(x) for x in s.universe)
    today_et = et_now.strftime("%Y-%m-%d") if is_crypto_universe else effective_us_trading_date(now).isoformat()
    strict_paper = runner.mode == "paper" and s.strategy_mode in _PURE_MATH_NO_LLM_STRATEGIES
    current_ym = today_et[:7] if strict_paper else et_now.strftime("%Y-%m")
    us_phase = "crypto_24_7" if is_crypto_universe else us_session_phase(now)
    session_scale = (
        1.0
        if (is_crypto_universe or s.allow_extended_hours_orders)
        else us_session_position_scale(us_phase, s)
    )
    held = {sym: p for sym, p in positions.items() if p.quantity > 1e-6}
    open_sell = {o.symbol for o in open_orders if o.side == "SELL"}
    open_buy = {o.symbol for o in open_orders if o.side == "BUY"}

    # 快层：盘中硬止损（不受 LLM 状态影响）
    stop_syms: set[str] = set()
    for sym, pos in held.items():
        if sym == s.defensive_symbol or sym in open_sell:
            continue
        q = quotes.get(sym)
        if q is None or q.bid <= 0 or pos.avg_price <= 0:
            continue
        ret = (q.bid - pos.avg_price) / pos.avg_price
        if ret <= -s.intraday_stop_loss_pct:
            reason = f"盘中硬止损触发 ({ret:.2%})"
            stop_syms.add(sym)
            exits.append((
                OrderIntent(symbol=sym, side="SELL", quote=q, desired_quantity=pos.quantity, reason=reason),
                True,
            ))
            signals[sym] = {"action": "SELL", "reason": reason}
            runner.journal.record("signal", {"symbol": sym, "action": "SELL", "reason": reason}, now=now)

    open_buy_notional = sum(
        float(o.quantity) * float(o.limit_price)
        for o in open_orders
        if str(o.side).upper() == "BUY"
    )
    held_mv = sum(
        p.quantity * (quotes[sym].mid if sym in quotes and quotes[sym].mid > 0 else p.avg_price)
        for sym, p in held.items()
    )
    equity = float(cash) + open_buy_notional + held_mv

    # 慢层：每个美东月只调仓一次，调仓完成前每个周期继续推进
    state = runner._read_swing_state()
    owner = {}
    if strict_paper:
        owner = {"mode": runner.mode, "strategy_mode": s.strategy_mode, "venue": getattr(runner.market, "venue_id", None),
                 "rebalance_id": getattr(runner.broker, "rebalance_id", None)}
    # 旧版只有月份，无法证明本月由当前模拟策略完成。实盘不因缺少新字段重复调仓。
    complete = state.get("last_rebalance_ym") == current_ym
    if strict_paper:
        complete = complete and all(state.get(k) == v for k, v in owner.items())
    target = runner._swing_targets(now, today_et, held)

    def explain_pause(reason: str, missing: set[str]) -> None:
        signals["_swing"] = {"action": "HOLD", "reason": reason}
        # 仅解释当前股票池，不补评分、买卖指令或订单。保护性卖出优先。
        for name in dict.fromkeys((*held, *(target or {}), *s.universe)):
            if name in signals:
                continue
            role = "已持仓" if name in held else "观察中"
            if target and name in target:
                role += " · 本期目标"
            detail = "该标的缺少有效报价" if name in missing else reason
            signals[name] = {"reason": f"{role} · {detail}", "llm_light": llm_lights.get(name, "missing")}

    if not target and (strict_paper or not complete):
        reason = "本月已调仓，日线或目标仓位未通过检查，暂不评分" if complete else "日线或目标仓位未通过检查，本次不调仓"
        if strict_paper:
            explain_pause(reason, set())
        else:
            signals["_swing"] = {"action": "HOLD", "reason": reason}
        return exits, entries, signals

    if strict_paper:
        missing = set()
        for sym in target.keys() | held.keys():
            q = quotes.get(sym)
            if (q is None or q.symbol != sym or not 0 < q.bid <= q.ask or not math.isfinite(q.ask)
                    or not 0 <= (ensure_utc(now) - ensure_utc(q.timestamp)).total_seconds() <= s.max_quote_age_s):
                missing.add(sym)
        if missing:
            reason = "本月已调仓，持仓或目标标的缺少有效报价，暂不评分" if complete else "持仓或目标标的缺少有效报价，本次不调仓"
            if not complete:
                runner._last_risk_reject = {"time": now.isoformat(), "symbol": min(missing), "side": "", "reason": reason}
            explain_pause(reason, missing)
            return exits, entries, signals

    if complete:
        _populate_swing_universe_signals(
            runner,
            signals,
            today_et=today_et,
            target=target or {},
            held=held,
            quotes=quotes,
            equity=equity,
            us_phase=us_phase,
            session_scale=session_scale,
            rebalance_done=True,
        )
        return exits, entries, signals

    non_target = [sym for sym in held if sym not in target and sym not in stop_syms]
    for sym in non_target:
        if sym in open_sell:
            continue
        q = quotes.get(sym)
        exits.append((
            OrderIntent(symbol=sym, side="SELL", quote=q, desired_quantity=held[sym].quantity, reason="月度调仓轮出"),
            False,
        ))
        signals[sym] = {"action": "SELL", "reason": "月度调仓轮出"}

    # 在池超配标的减仓路径：如 100% SHY -> 25% SHY + 75% 股票，先部分卖出超配持仓释放现金再建仓
    trimmed_syms: list[str] = []
    unresolved_overweight: list[str] = []
    if equity > 0.0:
        for sym, pos in held.items():
            if sym not in target or sym in stop_syms:
                continue
            # 盘前和夜盘只限制新增仓位，不能因此卖出符合完整目标的旧仓。
            eff_weight = float(target[sym]) * (1.0 if strict_paper else session_scale)
            q = quotes.get(sym)
            px = q.mid if (q is not None and q.mid > 0) else pos.avg_price
            if px <= 0:
                continue
            cur_mv = pos.quantity * px
            cur_weight = cur_mv / equity
            if cur_weight <= eff_weight + 0.05:
                continue
            if sym in open_sell:
                unresolved_overweight.append(sym)
                continue
            if q is None or q.bid <= 0:
                unresolved_overweight.append(sym)
                continue
            excess_notional = max(0.0, cur_mv - equity * eff_weight)
            raw_trim_qty = min(float(pos.quantity), excess_notional / px)
            if s.allow_fractional:
                scale = 10 ** int(s.qty_decimals)
                trim_qty = min(float(pos.quantity), math.floor(raw_trim_qty * scale + 1e-9) / scale)
            else:
                trim_qty = float(math.floor(raw_trim_qty + 1e-9))
            if trim_qty <= 0.0 or trim_qty * q.bid < s.min_order_notional_usd:
                unresolved_overweight.append(sym)
                continue
            exits.append((
                OrderIntent(
                    symbol=sym,
                    side="SELL",
                    quote=q,
                    desired_quantity=trim_qty,
                    sell_quantity=trim_qty,
                    reason="月度调仓超配减仓",
                ),
                False,
            ))
            signals[sym] = {"action": "SELL", "reason": "月度调仓超配减仓"}
            trimmed_syms.append(sym)

    pending_exit = bool(non_target) or bool(trimmed_syms) or bool(open_sell) or bool(stop_syms)
    if pending_exit:
        _populate_swing_universe_signals(
            runner,
            signals,
            today_et=today_et,
            target=target,
            held=held,
            quotes=quotes,
            equity=equity,
            us_phase=us_phase,
            session_scale=session_scale,
            rebalance_done=False,
        )
        return exits, entries, signals

    def blocked(sym: str) -> bool:
        if sym in stopped_out:
            return True
        if not s.llm_required or s.strategy_mode in _PURE_MATH_NO_LLM_STRATEGIES:
            return False
        return (not llm_fresh) or (llm_lights.get(sym, "missing") not in {"green", "yellow"})

    base_eq = equity if equity > 0 else s.capital_usd
    rem_cash = max(0.0, float(cash))
    llm_active = bool(s.llm_required) and s.strategy_mode not in _PURE_MATH_NO_LLM_STRATEGIES

    settled = not (strict_paper and (open_buy or unresolved_overweight or runner.dry_run_orders))
    for sym, weight in sorted(target.items(), key=lambda kv: (-kv[1], kv[0])):
        eff_weight = weight * session_scale
        is_topup = sym in held
        if is_topup:
            pos = held[sym]
            px = quotes[sym].mid if (sym in quotes and quotes[sym].mid > 0) else pos.avg_price
            cur_mv = pos.quantity * px
            cur_weight = cur_mv / equity if equity > 0 else 1.0
            # 非 RTH 降仓期间若距离满权重仍有缺口，保持 settled=False 等待常规盘开盘自动补齐
            if session_scale < 1.0 - 1e-6 and (weight - cur_weight) > 0.05:
                settled = False
            if (eff_weight - cur_weight) <= 0.05:
                continue
        else:
            cur_mv = 0.0

        if sym in open_buy or blocked(sym):
            settled = False  # 买单尚未成交，或被红灯/缺失评估/AI 过期/当日止损拦住：本月调仓未完结
            continue

        light = llm_lights.get(sym, "missing")
        full_cap = (
            s.strategy_mode in _DEFENSIVE_FULL_CAP_STRATEGIES
            and sym == s.defensive_symbol
        )
        pos_cap = (
            base_eq
            * (1.0 if full_cap else s.max_position_pct)
            * session_scale
            * (0.5 if (llm_active and light == "yellow") else 1.0)
        )
        rem_pos_cap = max(0.0, pos_cap - cur_mv) if is_topup else pos_cap
        target_delta = max(0.0, equity * eff_weight - cur_mv)
        desired = min(target_delta, rem_pos_cap, s.max_order_notional_usd, rem_cash)
        desired = math.floor(desired * 100 + 1e-9) / 100
        if desired < s.min_order_notional_usd:
            if session_scale < 1.0 - 1e-6 and (weight * equity - cur_mv) >= s.min_order_notional_usd:
                settled = False
            elif unresolved_overweight and min(target_delta, rem_pos_cap, s.max_order_notional_usd) >= s.min_order_notional_usd:
                settled = False
            continue  # 差额或可用额度低于最小下单门槛，视为该标的当前时段已处理
        rem_cash = max(0.0, rem_cash - desired)
        settled = False
        phase_tag = (
            f" [{us_phase} {session_scale:.0%}流动性折减]"
            if session_scale < 1.0 - 1e-6
            else ""
        )
        reason = (
            f"月度调仓补仓 目标权重 {eff_weight:.0%}{phase_tag}"
            if is_topup
            else f"月度调仓建仓 目标权重 {eff_weight:.0%}{phase_tag}"
        )
        entries.append((
            weight,
            OrderIntent(
                symbol=sym,
                side="BUY",
                quote=quotes.get(sym),
                desired_notional=desired,
                reason=reason,
                allow_topup=is_topup,
            ),
        ))
        signals[sym] = {"action": "BUY", "reason": reason, "strength": weight}

    if settled:
        try:
            atomic_write_json(
                runner.swing_state_path,
                {"last_rebalance_ym": current_ym, "updated_at": now.isoformat(), **owner},
            )
        except OSError as err:
            logger.warning("写入 swing_state 失败：%s", err)
        runner.journal.record("rebalance", {"month": current_ym, "target": target}, now=now)
    _populate_swing_universe_signals(
        runner,
        signals,
        today_et=today_et,
        target=target,
        held=held,
        quotes=quotes,
        equity=equity,
        us_phase=us_phase,
        session_scale=session_scale,
        rebalance_done=settled,
    )
    return exits, entries, signals


def execute_intraday_pulse_intents(
    runner: TradingRunner,
    now: datetime,
    quotes: dict[str, Quote],
    positions: dict,
    open_orders: list,
    cash: float,
    stopped_out: set[str],
    llm_lights: dict[str, str],
    llm_fresh: bool = True,
) -> tuple[list[tuple[OrderIntent, bool]], list[tuple[float, OrderIntent]], dict[str, dict]]:
    """PrismPulse-US 美股 20 股秒级微观动量与 VWAP 脉冲短线执行器（1s~2s 高速闭环）。"""
    from quant_system.strategy.intraday_pulse import (
        PulseParams,
        TickRingBuffer,
        compute_pulse_snapshot,
        evaluate_pulse_exit,
    )

    s = runner.settings
    et_now = now.astimezone(ET)
    today_et = et_now.strftime("%Y-%m-%d")
    now_ts = now.timestamp()

    tick_buf: TickRingBuffer | None = getattr(runner, "_pulse_tick_buf", None)
    if tick_buf is None:
        tick_buf = TickRingBuffer(max_samples=240)
        runner._pulse_tick_buf = tick_buf
    mbars_ts: dict[str, float] = getattr(runner, "_pulse_mbars_ts", None)
    if mbars_ts is None:
        mbars_ts = {}
        runner._pulse_mbars_ts = mbars_ts
    stop_cd: dict[str, float] = getattr(runner, "_pulse_stop_cooldown", None)
    if stop_cd is None:
        stop_cd = {}
        runner._pulse_stop_cooldown = stop_cd
    exit_cd: dict[str, float] = getattr(runner, "_pulse_exit_cooldown", None)
    if exit_cd is None:
        exit_cd = {}
        runner._pulse_exit_cooldown = exit_cd
    stopout_counts: dict[str, int] = getattr(runner, "_pulse_stopout_counts", None)
    if stopout_counts is None:
        stopout_counts = {}
        runner._pulse_stopout_counts = stopout_counts
    confirm_streak: dict[str, int] = getattr(runner, "_pulse_confirm_streak", None)
    if confirm_streak is None:
        confirm_streak = {}
        runner._pulse_confirm_streak = confirm_streak
    if getattr(runner, "_pulse_state_day", None) != today_et:
        stop_cd.clear()
        exit_cd.clear()
        stopout_counts.clear()
        confirm_streak.clear()
        runner._pulse_state_day = today_et

    eval_universe = tuple(dict.fromkeys([*s.universe, *(sym for sym, p in positions.items() if p.quantity > 1e-6)]))
    bench_sym = "BTCUSDT" if any(is_crypto_symbol(sym) for sym in eval_universe) else ALPHA_BENCHMARK_SYMBOL
    all_syms = list(dict.fromkeys((*eval_universe, bench_sym)))

    # 1. 秒级注入全部实时盘口报价（0 外部 IO）
    tick_buf.ingest_quotes(quotes, now_ts, today_et)

    # 2. 每日仅首轮拉取一次轻量昨收日线（history_days=14），后续每秒 100% 内存命中
    bars_map = runner._load_daily_bars_cached(all_syms, now, today_et, max(10, int(getattr(STRATEGY_REGISTRY.get(s.strategy_mode), "history_days", 14) or 14)))
    prev_closes: dict[str, float] = {}
    for sym in all_syms:
        dbars = bars_map.get(sym) or []
        if dbars:
            prev_closes[sym] = float(dbars[-1].close)

    # 3. 智能节流增量拉取 1m K 线（每标的 >= 18s 冷却，单轮最多轮询 2 只，确保每轮 < 250ms 丝滑完成）
    held = {sym: p for sym, p in positions.items() if p.quantity > 1e-6}
    if hasattr(runner.market, "minute_bars"):
        session_open_dt = datetime(et_now.year, et_now.month, et_now.day, 9, 30, tzinfo=ET)
        # 优先刷新持仓股与距上次刷新最久的活跃股
        stale_candidates = sorted(
            eval_universe,
            key=lambda sym: (0 if sym in held else 1, mbars_ts.get(sym, 0.0)),
        )
        fetched_this_tick = 0
        for sym in stale_candidates:
            if fetched_this_tick >= 2:
                break
            if (now_ts - mbars_ts.get(sym, 0.0)) < 18.0:
                continue
            mbars_ts[sym] = now_ts
            fetched_this_tick += 1
            try:
                existing_today = [
                    b for b in runner.bar_store.closed_bars(sym, now)
                    if b.timestamp.astimezone(ET).date() == et_now.date()
                ]
                m_start = (now - timedelta(minutes=15)) if len(existing_today) >= 5 else session_open_dt
                if m_start > now:
                    m_start = now - timedelta(minutes=15)
                mbars = runner.market.minute_bars(sym, m_start, now)
                if mbars:
                    runner.bar_store.update(sym, mbars, now)
            except Exception:  # noqa: BLE001
                continue

    # 4. 计算基准 QQQ 的日内实时涨幅与 45s 速度
    bench_q = quotes.get(bench_sym)
    bench_prev = prev_closes.get(bench_sym)
    if bench_q is not None and bench_q.mid > 0:
        b_open = bench_prev if (bench_prev and bench_prev > 0) else tick_buf.day_summary(bench_sym, bench_q.mid)["open"]
        bench_ret = (bench_q.mid / b_open - 1.0) if b_open > 1e-9 else 0.0
    else:
        bench_ret = 0.0
    bench_vel_45s = tick_buf.velocity(bench_sym, 45.0, now_ts)

    p_params = PulseParams(
        max_positions=max(1, int(s.max_positions)),
        slot_weight=float(s.max_position_pct),
        max_spread_bps=float(s.max_spread_bps),
        flatten_at_et=str(s.flatten_at_et),
    )

    # 5. 秒级评估全池 20 只标的快照
    snaps: dict[str, Any] = {}
    for sym in eval_universe:
        q = quotes.get(sym)
        if q is None or q.mid <= 0:
            continue
        today_mbars = [
            b for b in runner.bar_store.closed_bars(sym, now)
            if b.timestamp.astimezone(ET).date() == et_now.date()
        ]
        snap = compute_pulse_snapshot(
            sym,
            q,
            session_minute_bars=today_mbars,
            prev_daily_close=prev_closes.get(sym),
            tick_buf=tick_buf,
            bench_intraday_ret=bench_ret,
            bench_vel_45s=bench_vel_45s,
            now_ts=now_ts,
            params=p_params,
        )
        if snap is not None:
            snaps[sym] = snap

    state = runner._read_alpha_state()
    if str(state.get("day") or "") == today_et:
        saved_cd = state.get("stop_cooldowns")
        if isinstance(saved_cd, dict):
            for cd_sym, cd_until in saved_cd.items():
                try:
                    ts_val = float(cd_until)
                except (TypeError, ValueError):
                    continue
                if ts_val > now_ts:
                    stop_cd[str(cd_sym).upper()] = max(stop_cd.get(str(cd_sym).upper(), 0.0), ts_val)
        saved_exit_cd = state.get("reentry_cooldowns")
        if isinstance(saved_exit_cd, dict):
            for cd_sym, cd_until in saved_exit_cd.items():
                try:
                    ts_val = float(cd_until)
                except (TypeError, ValueError):
                    continue
                if ts_val > now_ts:
                    exit_cd[str(cd_sym).upper()] = max(exit_cd.get(str(cd_sym).upper(), 0.0), ts_val)
        saved_sc = state.get("stopout_counts")
        if isinstance(saved_sc, dict):
            for sc_sym, cnt in saved_sc.items():
                try:
                    c_val = int(cnt)
                except (TypeError, ValueError):
                    continue
                if c_val > 0:
                    stopout_counts[str(sc_sym).upper()] = max(stopout_counts.get(str(sc_sym).upper(), 0), c_val)

    has_crypto = any(is_crypto_symbol(sym) for sym in eval_universe)
    session_open_et = datetime(et_now.year, et_now.month, et_now.day, 9, 30, tzinfo=ET)
    mins_since_open = (et_now - session_open_et).total_seconds() / 60.0
    in_open_warmup = (
        p_params.open_warmup_minutes > 0.0
        and not has_crypto
        and 0.0 <= mins_since_open < p_params.open_warmup_minutes
    )
    in_eod_cutoff = False
    eod_cutoff_label = str(p_params.entry_cutoff_et or "15:40")
    if not has_crypto:
        c_dts = [
            dt for dt in (
                effective_flatten_time(et_now.date(), p_params.entry_cutoff_et),
                effective_flatten_time(et_now.date(), p_params.flatten_at_et),
            )
            if dt is not None
        ]
        if c_dts:
            earliest_cutoff = min(c_dts)
            eod_cutoff_label = earliest_cutoff.strftime("%H:%M")
            in_eod_cutoff = et_now >= earliest_cutoff

    pos_meta: dict[str, dict] = dict(state.get("positions") or {})
    day_meta: dict[str, dict] = {}
    for sym, sp in snaps.items():
        day_meta[sym] = {"open": sp.session_open, "high": sp.session_high, "low": sp.session_low}

    open_sell = {o.symbol for o in open_orders if str(o.side).upper() == "SELL"}
    open_buy = {o.symbol for o in open_orders if str(o.side).upper() == "BUY"}
    for old_sym in list(pos_meta.keys()):
        if old_sym not in held and old_sym not in open_buy:
            pos_meta.pop(old_sym, None)

    # 更新连续多轮确认防抖计数（单 tick 跳价毛刺绝不误触发）
    for sym in set(s.universe):
        sp = snaps.get(sym)
        if (
            sp is not None
            and sp.entry_mode != "WATCH"
            and sp.score >= p_params.min_entry_score
            and llm_lights.get(sym, "green") != "red"
        ):
            confirm_streak[sym] = confirm_streak.get(sym, 0) + 1
        else:
            confirm_streak[sym] = 0

    max_stops_day = max(1, int(p_params.max_stopouts_per_symbol_per_day))
    req_confirm = max(1, int(p_params.min_confirm_ticks))

    # 统计场外最高分可买脉冲候选（过滤冷却期、当日止损封禁与未确认毛刺）
    outside_actionable = sorted(
        (
            sp for sym, sp in snaps.items()
            if sym in set(s.universe)
            and sym not in held
            and sym not in open_buy
            and sp.entry_mode != "WATCH"
            and sp.score >= p_params.min_entry_score
            and llm_lights.get(sym, "green") != "red"
            and now_ts >= max(stop_cd.get(sym, 0.0), exit_cd.get(sym, 0.0))
            and stopout_counts.get(sym, 0) < max_stops_day
        ),
        key=lambda x: (-x.score, x.symbol),
    )
    top_out_score = outside_actionable[0].score if (outside_actionable and not in_eod_cutoff) else 0.0
    top_out_sym = outside_actionable[0].symbol if (outside_actionable and not in_eod_cutoff) else ""

    exits: list[tuple[OrderIntent, bool]] = []
    entries: list[tuple[float, OrderIntent]] = []
    signals: dict[str, dict] = {}
    exiting_syms: set[str] = set()

    # 6. 出场最高优先级：每秒按实时 Bid 价评估五重果断平仓机制
    for sym, pos in held.items():
        q = quotes.get(sym)
        sp = snaps.get(sym)
        cur_px = q.mid if (q and q.mid > 0) else pos.avg_price
        bid_px = q.bid if (q and q.bid > 0) else cur_px
        meta = pos_meta.get(sym)
        if meta is None:
            opened_ts = now_ts
            if getattr(pos, "entry_time", None):
                try:
                    opened_ts = datetime.fromisoformat(str(pos.entry_time)).timestamp()
                except Exception:  # noqa: BLE001
                    opened_ts = now_ts
            meta = {
                "high_water_mark": max(pos.avg_price, cur_px, bid_px),
                "entry_mode": "ORB_BREAKOUT",
                "entry_day": today_et,
                "opened_ts": opened_ts,
            }
            pos_meta[sym] = meta
        else:
            meta["high_water_mark"] = max(float(meta.get("high_water_mark") or pos.avg_price), pos.avg_price, cur_px, bid_px)
            if "opened_ts" not in meta:
                meta["opened_ts"] = now_ts

        hwm = float(meta["high_water_mark"])
        held_mins = max(0.0, (now_ts - float(meta.get("opened_ts") or now_ts)) / 60.0)
        ai_light = llm_lights.get(sym, "green")

        dec = evaluate_pulse_exit(
            symbol=sym,
            entry_price=pos.avg_price,
            high_water_mark=hwm,
            bid_price=bid_px,
            held_minutes=held_mins,
            snap=sp,
            ai_light=ai_light,
            now_et=et_now,
            top_outside_score=top_out_score,
            top_outside_symbol=top_out_sym,
            params=p_params,
        )
        cur_pnl_pct = (bid_px / max(pos.avg_price, 1e-6) - 1.0) * 100.0
        signals[sym] = {
            "action": "SELL" if dec.should_exit else "HOLD",
            "score": sp.score if sp is not None else 55.0,
            "entry_mode": "HOLDING",
            "reason": dec.reason if dec.should_exit else (
                f"秒级持仓追踪 ({cur_pnl_pct:+.2f}%)｜最高 ${hwm:.2f}｜止损 ${dec.hard_stop_price:.2f}"
                + (f"｜移动止盈 ${dec.trailing_stop_price:.2f}" if dec.trailing_stop_price else "")
                + (f"｜VWAP ${sp.vwap:.2f}" if sp is not None else "")
            ),
            "stop_price": dec.hard_stop_price,
            "trailing_stop": dec.trailing_stop_price,
            "high_water_mark": round(hwm, 4),
            "regime": "PULSE_ACTIVE",
            "ml_bonus": 0.0,
            "ml_shadow_bonus": round((sp.rel_strength_qqq * 100.0) if sp else 0.0, 2),
            "vwap": sp.vwap if sp is not None else None,
        }
        if dec.should_exit and sym not in open_sell:
            exiting_syms.add(sym)
            if dec.stopped_out:
                stop_cd[sym] = max(stop_cd.get(sym, 0.0), now_ts + p_params.cooldown_seconds_after_stop)
                stopout_counts[sym] = stopout_counts.get(sym, 0) + 1
            else:
                exit_cd[sym] = max(exit_cd.get(sym, 0.0), now_ts + p_params.cooldown_seconds_after_exit)
            exits.append((
                OrderIntent(symbol=sym, side="SELL", quote=q, desired_quantity=pos.quantity, reason=dec.reason),
                dec.stopped_out,
            ))
            runner.journal.record(
                "signal",
                {"symbol": sym, "action": "SELL", "exit_type": dec.exit_type, "reason": dec.reason},
                now=now,
            )

    # 7. 为全部未持仓股票池填充实时秒级评分与微观理由
    for sym in s.universe:
        if sym in signals:
            continue
        sp = snaps.get(sym)
        if sp is None:
            signals[sym] = {
                "action": "HOLD",
                "score": 0.0,
                "entry_mode": "WATCH",
                "reason": "等待实时买卖盘报价...",
                "regime": "EOD_NO_NEW_ENTRY" if in_eod_cutoff else ("OPEN_WARMUP" if in_open_warmup else "PULSE_ACTIVE"),
            }
            continue
        cd_left = max(0.0, max(stop_cd.get(sym, 0.0), exit_cd.get(sym, 0.0)) - now_ts)
        warmup_left = max(0.0, (p_params.open_warmup_minutes - mins_since_open) * 60.0) if in_open_warmup else 0.0
        rsn = sp.reason
        if stopout_counts.get(sym, 0) >= max_stops_day:
            rsn += f"｜当日止损达 {stopout_counts[sym]} 次已封禁"
        elif cd_left > 0:
            rsn += f"｜平仓冷却 {cd_left:.0f}s"
        if warmup_left > 0:
            rsn += f"｜开盘前{int(p_params.open_warmup_minutes)}分钟冷静观察（余 {warmup_left:.0f}s，构建真实 ORB 区间）"
        if in_eod_cutoff:
            rsn += f"｜尾盘禁开仓（{eod_cutoff_label} ET 起只出不进）"
        signals[sym] = {
            "action": "HOLD",
            "score": sp.score,
            "entry_mode": sp.entry_mode,
            "reason": rsn,
            "regime": "EOD_NO_NEW_ENTRY" if in_eod_cutoff else ("OPEN_WARMUP" if in_open_warmup else "PULSE_ACTIVE"),
            "ml_bonus": 0.0,
            "ml_shadow_bonus": round(sp.rel_strength_qqq * 100.0, 2),
            "vwap": sp.vwap,
        }

    # 8. 日内精选入场狙击：开盘冷静期、尾盘禁开仓、连续确认防抖、每轮最多开 1 笔防单秒同向满仓
    raw_cash = float(runner.broker.cash())
    held_mv = sum(
        p.quantity * (quotes[sym].mid if sym in quotes and quotes[sym].mid > 0 else p.avg_price)
        for sym, p in held.items()
    )
    equity = max(float(s.capital_usd), raw_cash + held_mv) if (raw_cash + held_mv) <= 0 else (raw_cash + held_mv)
    active_after_exit = (set(held.keys()) - exiting_syms) | (open_buy - set(held.keys()))
    open_slots = max(0, int(s.max_positions) - len(active_after_exit))

    rem_cash = max(0.0, float(cash))
    opened_this_tick = 0
    if (
        (not in_open_warmup)
        and (not in_eod_cutoff)
        and open_slots > 0
        and outside_actionable
        and rem_cash >= s.min_order_notional_usd
    ):
        for cand in outside_actionable:
            if open_slots <= 0 or opened_this_tick >= 1 or rem_cash < s.min_order_notional_usd:
                break
            sym = cand.symbol
            if confirm_streak.get(sym, 0) < req_confirm:
                signals[sym]["reason"] = f"{cand.reason}｜防抖确认中 ({confirm_streak.get(sym, 0)}/{req_confirm})"
                continue
            q = quotes.get(sym)
            if q is None or q.ask <= 0:
                continue
            light = llm_lights.get(sym, "missing")
            if light == "red":
                continue
            # 严格对齐 gate.py 单仓上限与黄灯半仓规则，留 1.5% 缓冲覆盖限价偏移确保 100% 放行成交
            pos_cap = equity * float(s.max_position_pct)
            if light == "yellow" and s.llm_required and s.strategy_mode not in _PURE_MATH_NO_LLM_STRATEGIES:
                pos_cap *= 0.5
            desired = min(
                float(s.max_order_notional_usd),
                pos_cap * 0.985,
                rem_cash * 0.985,
            )
            desired = math.floor(desired * 100.0) / 100.0
            if desired < max(float(s.min_order_notional_usd), q.ask * (1.0 if not s.allow_fractional else 0.01)):
                continue

            open_slots -= 1
            opened_this_tick += 1
            confirm_streak[sym] = 0
            rem_cash = max(0.0, rem_cash - desired)
            buy_reason = f"[{cand.entry_mode}] 评分 {cand.score:.1f}｜{cand.reason}"
            entries.append((
                cand.score,
                OrderIntent(
                    symbol=sym,
                    side="BUY",
                    quote=q,
                    desired_notional=desired,
                    reason=buy_reason,
                ),
            ))
            signals[sym]["action"] = "BUY"
            signals[sym]["reason"] = buy_reason
            pos_meta[sym] = {
                "high_water_mark": q.ask,
                "entry_mode": cand.entry_mode,
                "entry_day": today_et,
                "opened_ts": now_ts,
            }
            runner.journal.record(
                "signal",
                {"symbol": sym, "action": "BUY", "mode": cand.entry_mode, "score": cand.score, "reason": buy_reason},
                now=now,
            )

    active_cd = {k: round(v, 2) for k, v in stop_cd.items() if v > now_ts}
    active_exit_cd = {k: round(v, 2) for k, v in exit_cd.items() if v > now_ts}
    active_stop_counts = {k: int(v) for k, v in stopout_counts.items() if int(v) > 0}
    regime_tag = "EOD_NO_NEW_ENTRY" if in_eod_cutoff else ("OPEN_WARMUP" if in_open_warmup else "PULSE_ACTIVE")
    if in_eod_cutoff:
        regime_desc = (
            f"尾盘禁开仓保护中（美东 {eod_cutoff_label} 起只出不进，{p_params.flatten_at_et} ET 统一清仓不隔夜，零死循环）｜"
            f"基准 {bench_sym} 日内 {bench_ret:+.2%}"
        )
    elif in_open_warmup:
        regime_desc = (
            f"开盘前 {int(p_params.open_warmup_minutes)} 分钟冷静观察期（收集真实 15m ORB 区间，避开开盘宽点差毛刺）｜"
            f"基准 {bench_sym} 日内 {bench_ret:+.2%}"
        )
    else:
        regime_desc = (
            f"PrismPulse-US 日内精选狙击运行中（门禁 ≥{p_params.min_entry_score:.0f}分 · 双轮防抖确认 · 平仓冷却）｜"
            f"基准 {bench_sym} 日内 {bench_ret:+.2%} (45s脉冲 {bench_vel_45s:+.2%})"
        )
    try:
        atomic_write_json(
            runner.alpha_state_path,
            {
                "day": today_et,
                "regime": regime_tag,
                "regime_reason": regime_desc,
                "positions": pos_meta,
                "stop_cooldowns": active_cd,
                "reentry_cooldowns": active_exit_cd,
                "stopout_counts": active_stop_counts,
                "intraday": day_meta,
                "vol_signal": runner._last_vol_signal,
                "ml_model": runner._last_ml_info,
                "calm_bull_turbo": {
                    "enabled": False,
                    "target_gross_mult": 1.0,
                    "actual_gross_ratio": round(held_mv / max(equity, 1.0), 4),
                    "label": "日内精选脉冲狙击",
                },
                "updated_at": now.isoformat(),
            },
        )
    except OSError as err:
        logger.warning("写入 pulse alpha_state 失败：%s", err)

    return exits, entries, signals
