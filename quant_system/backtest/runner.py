"""历史 1 分钟 K 线回测引擎（复用线上策略与 PaperBroker，严禁未来函数）。"""

from __future__ import annotations

import json
import math
import tempfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from quant_system.broker.base import Quote
from quant_system.broker.paper_broker import PaperBroker
from quant_system.calendar import ET
from quant_system.config import Settings
from quant_system.data.bars import Bar, BarStore, DEFAULT_MAX_HISTORY_DATE, load_minute_csv
from quant_system.paths import BACKTEST_DIR, MINUTE_HISTORY_DIR
from quant_system.risk.gate import Approved, OrderIntent, RiskState, check_order
from quant_system.strategy.intraday_trend import IntradayTrendStrategy


def _approx_quote(bar: Bar, decision_time: datetime) -> Quote:
    # 收盘价 ± 1bp 半点差 + 1bp 滑点（合计每边 2bps 成本近似）
    ask = round(bar.close * 1.0002, 4)
    bid = round(bar.close * 0.9998, 4)
    return Quote(symbol=bar.symbol, bid=bid, ask=ask, last=bar.close, timestamp=decision_time)


def run_backtest(
    *,
    minute_dir: Path | None = None,
    settings: Settings | None = None,
    max_date: date = DEFAULT_MAX_HISTORY_DATE,
    output_path: Path | None = None,
) -> dict:
    """用历史 1 分钟数据按注册规则单次运行回测；数据不足时如实跳过。"""
    cfg = settings or Settings()
    # 历史回测无法回放实时的 Google News RSS，显式将 llm_required 设为 False（仅评估纯量化规则部分）
    bt_settings = Settings(
        capital_usd=cfg.capital_usd,
        max_order_notional_usd=cfg.max_order_notional_usd,
        max_positions=cfg.max_positions,
        max_position_pct=cfg.max_position_pct,
        max_orders_per_day=cfg.max_orders_per_day,
        daily_loss_limit_usd=cfg.daily_loss_limit_usd,
        max_quote_age_s=120,
        max_spread_bps=cfg.max_spread_bps,
        limit_offset_bps=cfg.limit_offset_bps,
        max_limit_deviation_pct=cfg.max_limit_deviation_pct,
        allow_fractional=cfg.allow_fractional,
        min_order_notional_usd=cfg.min_order_notional_usd,
        qty_decimals=cfg.qty_decimals,
        allow_extended_hours_orders=False,
        flatten_at_et=cfg.flatten_at_et,
        loop_seconds=cfg.loop_seconds,
        llm_required=False,
        universe=cfg.universe,
    )

    data_root = Path(minute_dir or MINUTE_HISTORY_DIR)
    loaded: dict[str, list[Bar]] = {}
    counts: dict[str, int] = {}
    for sym in bt_settings.universe:
        csv_path = data_root / f"{sym.lower()}.csv"
        bars = load_minute_csv(csv_path, sym, max_date=max_date, regular_only=True)
        counts[sym] = len(bars)
        if bars:
            loaded[sym] = bars

    total_bars = sum(counts.values())
    spy_bars = loaded.get("SPY", [])
    if total_bars < 100 or len(spy_bars) < 50:
        result = {
            "status": "skipped_insufficient_data",
            "reason": (
                f"历史 1 分钟数据覆盖不足（目录 {data_root} 合计仅 {total_bars} 根有效常规时段柱，"
                f"SPY 仅 {len(spy_bars)} 根），按登记原则跳过回测，不伪造结果。"
            ),
            "bar_counts": counts,
            "checked_at": datetime.now(timezone.utc).isoformat(),
        }
        _save_result(result, output_path)
        return result

    # 构造统一时间轴（按每根 bar 收盘时刻 timestamp + 1 分钟 触发评估，严禁偷看未收盘柱）
    all_times = sorted({b.timestamp + timedelta(minutes=1) for bars in loaded.values() for b in bars})
    by_sym_time: dict[tuple[str, datetime], Bar] = {
        (sym, b.timestamp): b for sym, bars in loaded.items() for b in bars
    }

    strategy = IntradayTrendStrategy()
    store = BarStore(maxlen=400)

    with tempfile.TemporaryDirectory() as tmpdir:
        broker = PaperBroker(Path(tmpdir) / "bt_ledger.json", initial_capital=bt_settings.capital_usd)
        equity_curve: list[tuple[str, float]] = []
        last_quotes: dict[str, Quote] = {}

        for now in all_times:
            broker._clock = lambda n=now: n  # noqa: SLF001
            bar_ts = now - timedelta(minutes=1)
            for sym in bt_settings.universe:
                bar = by_sym_time.get((sym, bar_ts))
                if bar is not None:
                    store.update(sym, [bar], now)
                    last_quotes[sym] = _approx_quote(bar, now)

            broker.sync(last_quotes)
            positions = broker.positions()
            cash = broker.available_cash()
            orders_today = broker.orders_today(now.astimezone(ET).date().isoformat())
            daily_pnl = broker.daily_pnl(now.astimezone(ET).date().isoformat())
            stopped = broker.stopped_out_symbols(now.astimezone(ET).date().isoformat())

            risk_state = RiskState(
                now=now,
                kill_switch_active=False,
                cash=cash,
                positions=positions,
                open_orders=broker.open_orders(),
                orders_today=orders_today,
                daily_pnl=daily_pnl,
                llm_fresh=True,
                llm_lights={s: "green" for s in bt_settings.universe},
            )

            exits: list[tuple[OrderIntent, bool]] = []
            entries: list[OrderIntent] = []
            for sym in bt_settings.universe:
                pos = positions.get(sym)
                closed = store.closed_bars(sym, now)
                sig = strategy.evaluate(
                    sym,
                    closed,
                    now,
                    settings=bt_settings,
                    position=pos,
                    available_cash=cash,
                    llm_light="green",
                    stopped_out_today=sym in stopped,
                )
                if sig is None:
                    continue
                if sig.action == "SELL" and pos is not None:
                    exits.append((
                        OrderIntent(sym, "SELL", last_quotes.get(sym), desired_quantity=pos.quantity, reason=sig.reason),
                        sig.stopped_out,
                    ))
                elif sig.action == "BUY":
                    entries.append(
                        OrderIntent(sym, "BUY", last_quotes.get(sym), desired_notional=sig.target_notional, reason=sig.reason)
                    )

            for intent, was_stopped in exits + [(e, False) for e in entries]:
                decision = check_order(intent, risk_state, bt_settings)
                if isinstance(decision, Approved):
                    broker.submit_limit(decision.symbol, decision.side, decision.quantity, decision.limit_price)
                    if was_stopped:
                        broker.mark_stopped_out(decision.symbol, now.astimezone(ET).date().isoformat())
                    risk_state = RiskState(
                        now=now,
                        kill_switch_active=False,
                        cash=broker.available_cash(),
                        positions=broker.positions(),
                        open_orders=broker.open_orders(),
                        orders_today=broker.orders_today(now.astimezone(ET).date().isoformat()),
                        daily_pnl=broker.daily_pnl(now.astimezone(ET).date().isoformat()),
                        llm_fresh=True,
                        llm_lights={s: "green" for s in bt_settings.universe},
                    )
            # 当前柱 t 产生的委托不在本柱撮合，统一在下一根柱 t+1 到达时由循环开头的 sync 撮合，避免同柱偷窥
            equity_curve.append((now.isoformat(), broker.mark_equity(last_quotes)))

        final_eq = equity_curve[-1][1] if equity_curve else bt_settings.capital_usd
        total_ret = (final_eq / bt_settings.capital_usd) - 1.0
        spy_start = spy_bars[0].close
        spy_end = spy_bars[-1].close
        spy_ret = (spy_end / spy_start) - 1.0

        # 计算最大回撤与日频夏普
        daily_last: dict[str, float] = {}
        for ts_str, eq in equity_curve:
            day_k = ts_str[:10]
            daily_last[day_k] = eq
        daily_vals = list(daily_last.values())
        peak = bt_settings.capital_usd
        max_dd = 0.0
        for val in daily_vals:
            peak = max(peak, val)
            if peak > 0:
                max_dd = min(max_dd, val / peak - 1.0)
        rets = [daily_vals[i] / daily_vals[i - 1] - 1.0 for i in range(1, len(daily_vals)) if daily_vals[i - 1] > 0]
        sharpe = 0.0
        if len(rets) >= 2:
            mean_r = sum(rets) / len(rets)
            var_r = sum((r - mean_r) ** 2 for r in rets) / (len(rets) - 1)
            if var_r > 0:
                sharpe = (mean_r / math.sqrt(var_r)) * math.sqrt(252)

        result = {
            "status": "completed",
            "start": all_times[0].isoformat(),
            "end": all_times[-1].isoformat(),
            "initial_capital": bt_settings.capital_usd,
            "final_equity": round(final_eq, 4),
            "total_return_pct": round(total_ret * 100, 2),
            "spy_buy_hold_return_pct": round(spy_ret * 100, 2),
            "max_drawdown_pct": round(max_dd * 100, 2),
            "sharpe": round(sharpe, 3),
            "trades": len(broker.fills()),
            "bar_counts": counts,
        }
        _save_result(result, output_path)
        return result


def run_cta_backtest(
    *,
    market: str = "crypto",
    interval: str = "15m",
    limit: int = 1500,
    allow_short: bool = True,
    output_path: Path | None = None,
    fast: bool = False,
    use_cache: bool = False,
    cache_dir: Path | None = None,
) -> dict:
    """直连 Lumen OS 本地 DuckDB 富数据仓与纯数学 CTA × Alpha-X v2 引擎运行 CLI 端到端回测验收。

    fast=True：轻量模式，跳过 BTC/非 BTC 对照基准等报告增强项（主回测指标不变）；
    use_cache=True：按确定性输入（市场/周期/深度/方向/轻量模式/代码指纹/富数据仓指纹）复用历史结果，
    CLI 默认开启，程序化调用默认关闭，避免测试与调试被旧缓存干扰。
    """
    import time

    from quant_system.backtest.cta_cache import (
        build_cache_key,
        cache_enabled_from_env,
        load_cached_result,
        store_cached_result,
    )
    from quant_system.research_os.service import run_pure_math_cta_service

    t0 = time.perf_counter()
    cache_key = ""
    if use_cache and cache_enabled_from_env():
        try:
            cache_key = build_cache_key(
                market=market,
                interval=interval,
                limit=max(200, int(limit)),
                allow_short=allow_short,
                fast=fast,
            )
        except Exception:  # noqa: BLE001 - 缓存指纹异常不得影响回测主流程
            cache_key = ""
    if cache_key:
        cached = load_cached_result(cache_key, cache_dir=cache_dir)
        if cached is not None:
            cached_result, created_utc = cached
            out = dict(cached_result)
            out["elapsed_ms"] = round((time.perf_counter() - t0) * 1000.0, 1)
            out["cache"] = {"hit": True, "key": cache_key[:12], "created_utc": created_utc}
            _save_result(out, output_path)
            return out

    res = run_pure_math_cta_service(
        market=market,
        interval=interval,
        limit=max(200, int(limit)),
        allow_short=allow_short,
        fast_mode=fast,
    )
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
    if not res.get("ok"):
        out = {"status": "failed", "elapsed_ms": elapsed_ms, "error": res.get("error", "CTA backtest failed")}
        _save_result(out, output_path)
        return out

    summary = {
        "status": "completed",
        "mode": "cta",
        "engine_version": res.get("engine_version", "pure_math_cta_alphax_v2"),
        "fast_mode": bool(fast),
        "skipped": list(res.get("skipped") or []),
        "causal_hmm": bool(res.get("causal_hmm", True)),
        "full_cov_vol_targeting": bool(res.get("full_cov_vol_targeting", True)),
        "alphax_tactical_enabled": bool(res.get("alphax_tactical_enabled", True)),
        "alphax_stops_triggered": int(res.get("alphax_stops_triggered", 0)),
        "max_gross_leverage": res.get("max_gross_leverage"),
        "market": res.get("market", market),
        "interval": res.get("interval", interval),
        "universe_size": res.get("universe_size"),
        "total_bars": res.get("total_bars"),
        "elapsed_ms": elapsed_ms,
        "in_sample_80": res.get("stage_b_in_sample_80"),
        "oos_20": res.get("stage_b_oos_20"),
        "walk_forward": res.get("walk_forward"),
        "oos_audit": res.get("oos_audit"),
        "three_tier_summary": {
            "dd_reduction_by_bridge_pct": (res.get("three_tier_bridge") or {}).get("dd_reduction_by_bridge_pct"),
            "turnover_reduction_by_bridge_pct": (res.get("three_tier_bridge") or {}).get("turnover_reduction_by_bridge_pct"),
        },
        "cost_breakdown": res.get("cost_breakdown"),
        "data_source": (res.get("data_meta") or {}).get("source"),
    }
    if cache_key:
        if summary.get("data_source") == "offline_deterministic_benchmark":
            summary["cache"] = {
                "hit": False,
                "key": cache_key[:12],
                "skipped": True,
                "reason": "offline_deterministic_benchmark",
            }
        else:
            summary["cache"] = {"hit": False, "key": cache_key[:12]}
            store_cached_result(cache_key, summary, cache_dir=cache_dir)
    _save_result(summary, output_path)
    return summary


def _save_result(payload: dict, output_path: Path | None) -> None:
    target = Path(output_path or (BACKTEST_DIR / "latest_result.json"))
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
