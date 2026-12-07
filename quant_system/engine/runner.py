"""主运行循环：60 秒一次行情采集、止损优先保护、LLM 风险刷新、策略评估与风控下单。"""

from __future__ import annotations

import contextlib
import json
import logging
import math
import os
import tempfile
import threading
import time
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Sequence

from quant_system.broker.base import BrokerError, Quote
from quant_system.broker.live_broker import LiveBroker
from quant_system.broker.paper_broker import PaperBroker
from quant_system.calendar import (
    ET,
    is_crypto_symbol,
    is_us_session_open,
    normalize_us_session_mode,
    us_session_phase,
)
from quant_system.config import (
    DEFAULT_STRATEGY_MODE,
    PAPER_DEFAULT_CAPITAL_USD,
    Settings,
    settings_for_strategy,
)
from quant_system.data.bars import Bar, BarStore, filter_closed_daily_bars
from quant_system.engine.journal import Journal, sanitize_text
from quant_system.engine.strategy_executors import (
    compute_swing_targets,
    execute_alpha_swing_intents,
    execute_intraday_pulse_intents,
    execute_swing_intents,
    fallback_calm_bull_multiplier,
)
from quant_system.io_utils import FileLock, atomic_write_json, ensure_utc
from quant_system.llm.risk_filter import LLMRiskFilter
from quant_system.options.live_vol_signal import LiveVolMonitor
from quant_system.paths import (
    ALPHA_STATE_PATH as _DEFAULT_ALPHA_STATE_PATH,
    KILL_SWITCH_PATH as _DEFAULT_KILL_SWITCH_PATH,
    LIVE_DIR as _DEFAULT_LIVE_DIR,
    LOGS_DIR as _DEFAULT_LOGS_DIR,
    PAPER_LEDGER_PATH as _DEFAULT_PAPER_LEDGER_PATH,
    PAPER_LOCK_PATH as _DEFAULT_PAPER_LOCK_PATH,
    STATUS_PATH as _DEFAULT_STATUS_PATH,
    SWING_STATE_PATH as _DEFAULT_SWING_STATE_PATH,
)
from quant_system.risk.gate import Approved, OrderIntent, Rejected, RiskState, check_order
from quant_system.secrets_store import get_vault_for_secrets_path
from quant_system.security.api_scope_auditor import OrderVelocityBreaker
from quant_system.security.audit_chain import TamperEvidentAuditChain
from quant_system.strategy.alpha_ml_scorer import MLModelState
from quant_system.strategy.alpha_stock_swing import (
    ALPHA_BENCHMARK_SYMBOL,
    compute_normalized_slot_weights,
)
from quant_system.strategy.intraday_trend import IntradayTrendStrategy

ALPHA_STATE_PATH = _DEFAULT_ALPHA_STATE_PATH
KILL_SWITCH_PATH = _DEFAULT_KILL_SWITCH_PATH
LIVE_DIR = _DEFAULT_LIVE_DIR
LOGS_DIR = _DEFAULT_LOGS_DIR
PAPER_LEDGER_PATH = _DEFAULT_PAPER_LEDGER_PATH
PAPER_LOCK_PATH = _DEFAULT_PAPER_LOCK_PATH
STATUS_PATH = _DEFAULT_STATUS_PATH
SWING_STATE_PATH = _DEFAULT_SWING_STATE_PATH

_fallback_calm_bull_multiplier = fallback_calm_bull_multiplier

logger = logging.getLogger(__name__)


def is_kill_switch_active(path: Path | None = None) -> bool:
    return Path(path or KILL_SWITCH_PATH).exists()


def enable_kill_switch(reason: str = "用户手动触发紧急停止", path: Path | None = None) -> Path:
    target = Path(path or KILL_SWITCH_PATH)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(f"{datetime.now(timezone.utc).isoformat()} {reason}\n", encoding="utf-8")
    return target


def disable_kill_switch(path: Path | None = None) -> bool:
    target = Path(path or KILL_SWITCH_PATH)
    if target.exists():
        target.unlink()
        return True
    return False


def _atomic_write_json(path: Path, payload: dict) -> None:
    try:
        atomic_write_json(path, payload)
    except OSError:
        pass


class FakeMarketFeed:
    """离线演练用假行情生成器（仅用于 --fake-data 端到端测试）。"""

    def __init__(self, symbols: tuple[str, ...]) -> None:
        self._symbols = symbols

    def quotes(self, symbols) -> dict[str, Quote]:
        now = datetime.now(timezone.utc)
        out: dict[str, Quote] = {}
        for i, sym in enumerate(symbols):
            base = 100.0 + i * 25.0
            out[sym] = Quote(
                symbol=sym,
                bid=round(base - 0.01, 2),
                ask=round(base + 0.01, 2),
                last=base,
                timestamp=now,
            )
        return out

    def minute_bars(self, symbol: str, start: datetime, end: datetime) -> list[Bar]:
        idx = self._symbols.index(symbol) if symbol in self._symbols else 0
        base = 100.0 + idx * 25.0
        cur = end.replace(second=0, microsecond=0) - timedelta(minutes=30)
        bars: list[Bar] = []
        for step in range(30):
            ts = cur + timedelta(minutes=step)
            price = round(base + math.sin(step * 0.25) * 0.4 + step * 0.03, 2)
            bars.append(
                Bar(
                    symbol=symbol,
                    timestamp=ts,
                    open=price - 0.05,
                    high=price + 0.12,
                    low=price - 0.10,
                    close=price,
                    volume=1500.0 + step * 20,
                )
            )
        return bars

    def daily_bars(self, symbol: str, start: datetime, end: datetime) -> list[Bar]:
        """300 根确定性日线（止于昨天，美东）；风险 ETF 漂移高于 SHY，供离线演练。"""
        idx = self._symbols.index(symbol) if symbol in self._symbols else 0
        drift = 0.00005 if symbol == "SHY" else 0.0002 + 0.00003 * idx
        last_day = end.astimezone(ET).date() - timedelta(days=1)
        px = 100.0
        bars: list[Bar] = []
        for step in range(300):
            day = last_day - timedelta(days=299 - step)
            px *= 1.0 + drift
            ts = datetime(day.year, day.month, day.day, 5, tzinfo=timezone.utc)
            bars.append(Bar(symbol=symbol, timestamp=ts, open=px, high=px, low=px, close=px, volume=1000.0))
        return bars


class TradingRunner:
    """交易主循环控制器。"""

    def __init__(
        self,
        *,
        mode: str,
        broker,
        market_client,
        strategy: IntradayTrendStrategy | None = None,
        risk_filter: LLMRiskFilter | None = None,
        settings: Settings | None = None,
        journal: Journal | None = None,
        status_path: Path | None = None,
        kill_switch_path: Path | None = None,
        clock: Callable[[], datetime] | None = None,
        swing_state_path: Path | None = None,
        alpha_state_path: Path | None = None,
        vol_monitor: LiveVolMonitor | None = None,
        alpha_overrides: dict | None = None,
        dry_run_orders: bool = False,
        secrets_path: Path | None = None,
        velocity_breaker: OrderVelocityBreaker | None = None,
    ) -> None:
        if mode not in {"paper", "live"}:
            raise ValueError(f"未知模式：{mode}")
        self.mode = mode
        self.broker = broker
        self.market = market_client
        self.strategy = strategy or IntradayTrendStrategy()
        self.alpha_overrides = dict(alpha_overrides) if (alpha_overrides and mode == "paper") else {}
        self.dry_run_orders = bool(dry_run_orders) and (mode == "paper")
        cfg = settings or Settings(mode=mode)
        if mode != "paper":
            cfg = replace(
                cfg,
                mode=mode,
                paper_calm_bull_margin_enabled=False,
                paper_max_gross_leverage=1.0,
            )
            if hasattr(self.broker, "set_max_gross_leverage"):
                self.broker.set_max_gross_leverage(1.0)
        self.settings = cfg
        self.risk_filter = risk_filter or LLMRiskFilter(settings=self.settings)
        self.journal = journal or Journal(LOGS_DIR)
        self.status_path = Path(status_path or STATUS_PATH)
        self.kill_switch_path = Path(kill_switch_path or KILL_SWITCH_PATH)
        self.secrets_path = Path(secrets_path) if secrets_path is not None else None
        self._velocity_breaker = velocity_breaker or OrderVelocityBreaker(
            venue="tradfi",
            kill_switch_path=self.kill_switch_path,
            audit_chain=TamperEvidentAuditChain(self.kill_switch_path.parent / "security_audit_chain.jsonl"),
        )
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self.bar_store = BarStore(maxlen=400)
        self.consecutive_errors = 0
        self.safe_paused = False
        self._last_error: str = ""
        self._last_risk_reject: dict[str, Any] | None = None
        self._last_heartbeat_at: datetime | None = None
        self._last_signals: dict[str, dict] = {}
        self._last_quotes: dict[str, Quote] = {}
        self.swing_state_path = Path(swing_state_path or SWING_STATE_PATH)
        self.alpha_state_path = Path(alpha_state_path or ALPHA_STATE_PATH)
        self._vol_monitor = vol_monitor
        self._daily_bars_cache: dict[tuple[str, str], list[Bar]] = {}
        self._target_cache: dict[str, dict[str, float]] = {}
        self._cache_day: str | None = None
        self._ml_model_day: str | None = None
        self._ml_model: MLModelState | None = None
        self._last_vol_signal: dict = {}
        self._last_ml_info: dict = {}
        self._last_calm_bull_turbo: dict = {}
        self._last_experimental_v45: dict = {}
        self._exp_engine = None
        self._exp_cache_key: tuple | None = None

    def _cache_quotes(self, quotes: dict[str, Quote]) -> None:
        for sym, q in (quotes or {}).items():
            if q is not None and math.isfinite(q.mid) and q.mid > 0:
                self._last_quotes[sym] = q

    def _reconcile_stale_open_orders(self, now: datetime, quotes: dict[str, Quote]) -> None:
        """清理跳空踏空的滞留限价卖单与超时冻结资金的未成交买单。"""
        stale_buy_max_age_s = max(180.0, float(self.settings.loop_seconds) * 3.0)
        now_utc = ensure_utc(now)
        for order in list(self.broker.open_orders()):
            o_side = str(order.side).upper()
            q = quotes.get(order.symbol)
            if o_side == "SELL" and q is not None and q.bid > 0 and order.limit_price > q.bid * 1.003:
                try:
                    self.broker.cancel(order.order_id)
                    self.journal.record(
                        "order_cancel",
                        {
                            "mode": self.mode,
                            "order_id": order.order_id,
                            "symbol": order.symbol,
                            "side": "SELL",
                            "limit_price": order.limit_price,
                            "bid": q.bid,
                            "reason": "sell_gapped_below_limit",
                        },
                        now=now,
                    )
                except BrokerError as cancel_err:
                    logger.warning("撤销跳空滞留卖单 %s 失败：%s", order.order_id, cancel_err)
            elif o_side == "BUY":
                age_s = (now_utc - ensure_utc(order.created_at)).total_seconds()
                if age_s > stale_buy_max_age_s:
                    try:
                        self.broker.cancel(order.order_id)
                        self.journal.record(
                            "order_cancel",
                            {
                                "mode": self.mode,
                                "order_id": order.order_id,
                                "symbol": order.symbol,
                                "side": "BUY",
                                "limit_price": order.limit_price,
                                "age_seconds": round(age_s, 1),
                                "reason": "stale_buy_timeout",
                            },
                            now=now,
                        )
                    except BrokerError as cancel_err:
                        logger.warning("撤销超时未成交买单 %s 失败：%s", order.order_id, cancel_err)

    def _execute_urgent_hard_stops(
        self,
        now: datetime,
        quotes: dict[str, Quote],
        kill_active: bool,
        *,
        alpha_mode: bool,
    ) -> dict[str, dict]:
        """在耗时分钟线/LLM 刷新前优先执行持仓硬止损，绝不让网络延迟阻滞保护性出场。"""
        urgent_signals: dict[str, dict] = {}
        stop_pct = float(self.settings.intraday_stop_loss_pct)
        if stop_pct <= 0.0:
            return urgent_signals
        if alpha_mode and not self.risk_filter.needs_refresh(now):
            return urgent_signals

        cur_positions = self.broker.positions()
        if not cur_positions:
            return urgent_signals
        open_sells = {o.symbol for o in self.broker.open_orders() if str(o.side).upper() == "SELL"}
        eff_stop_pct = max(0.08, stop_pct) if alpha_mode else stop_pct
        pre_state = self._refresh_risk_state(now, kill_active, False, {}, quotes=quotes)

        for sym, pos in cur_positions.items():
            if pos.quantity <= 1e-6 or sym == self.settings.defensive_symbol or sym in open_sells:
                continue
            q = quotes.get(sym)
            if q is None or q.bid <= 0 or pos.avg_price <= 0:
                continue
            ret = (q.bid - pos.avg_price) / pos.avg_price
            if ret <= -eff_stop_pct:
                reason = f"盘中硬止损触发 ({ret:.2%})"
                urgent_intent = OrderIntent(
                    symbol=sym,
                    side="SELL",
                    quote=q,
                    desired_quantity=pos.quantity,
                    reason=reason,
                )
                self.journal.record("signal", {"symbol": sym, "action": "SELL", "reason": reason}, now=now)
                try:
                    self._execute_intent(urgent_intent, pre_state, now, stopped_out=True)
                    urgent_signals[sym] = {"action": "SELL", "reason": reason}
                except BrokerError as sell_err:
                    err_msg = sanitize_text(f"{type(sell_err).__name__}: {sell_err}")
                    logger.error("紧急硬止损卖出 %s 失败（继续执行其余持仓保护出场）：%s", sym, err_msg)
                    self._last_error = err_msg
                    self.journal.record(
                        "error",
                        {
                            "mode": self.mode,
                            "symbol": sym,
                            "side": "SELL",
                            "stage": "urgent_hard_stop",
                            "message": err_msg,
                        },
                        now=now,
                    )
                    urgent_signals[sym] = {"action": "SELL", "reason": reason, "error": err_msg}
                pre_state = self._refresh_risk_state(now, kill_active, False, {}, quotes=quotes)
        return urgent_signals

    def run_cycle(self, *, force_active: bool = False) -> dict:
        now = self._clock()
        kill_active = is_kill_switch_active(self.kill_switch_path)
        is_crypto_uni = any(is_crypto_symbol(x) for x in self.settings.universe)
        sess_mode = normalize_us_session_mode(getattr(self.settings, "us_session_mode", "regular"), default="regular")
        session_phase = "crypto_24_7" if is_crypto_uni else us_session_phase(now)
        regular_open = (
            is_crypto_uni
            or is_us_session_open(now, sess_mode)
            or force_active
            or bool(self.settings.allow_extended_hours_orders)
        )

        if not regular_open:
            # 非交易时段仅每 5 分钟记录一次心跳，并保留收盘前最后有效 MTM 估值
            should_hb = (
                self._last_heartbeat_at is None
                or (now - self._last_heartbeat_at) >= timedelta(minutes=5)
            )
            if should_hb:
                self._last_heartbeat_at = now
                self.journal.record(
                    "heartbeat",
                    {
                        "mode": self.mode,
                        "session": session_phase,
                        "us_session_mode": sess_mode,
                        "kill_switch": kill_active,
                    },
                    now=now,
                )
            return self._write_status(
                now,
                self._last_quotes,
                kill_active,
                session_open=False,
                session_phase=session_phase,
            )

        quotes: dict[str, Quote] = {}
        try:
            alpha_mode = self.settings.strategy_mode == "alpha_stock_swing"
            pulse_mode = self.settings.strategy_mode == "intraday_pulse"
            bench_sym = "BTCUSDT" if any(is_crypto_symbol(x) for x in self.settings.universe) else ALPHA_BENCHMARK_SYMBOL
            held_and_open = (
                *self.broker.positions().keys(),
                *(o.symbol for o in self.broker.open_orders()),
            )
            quote_syms = list(
                dict.fromkeys(
                    (*self.settings.universe, bench_sym, *held_and_open)
                    if (alpha_mode or pulse_mode)
                    else (*self.settings.universe, *held_and_open)
                )
            )
            quotes = self.market.quotes(quote_syms)
            self._cache_quotes(quotes)

            prev_fill_count = len(self.broker.fills()) if hasattr(self.broker, "fills") else 0
            self.broker.sync(quotes if self.mode == "paper" else None)
            if hasattr(self.broker, "fills"):
                for fill in self.broker.fills()[prev_fill_count:]:
                    self.journal.record("fill", fill, now=now)

            # 1) 优先撤销跳空踏空卖单与超时滞留买单
            self._reconcile_stale_open_orders(now, quotes)

            # 2) 止损最高优先级：在分钟线与外部 LLM 刷新前先行触发硬止损出场
            urgent_signals = self._execute_urgent_hard_stops(
                now, quotes, kill_active, alpha_mode=alpha_mode
            )

            intraday = self.settings.strategy_mode == "intraday"
            for sym in (self.settings.universe if intraday else ()):
                have = len(self.bar_store.closed_bars(sym, now))
                bar_start = now - (timedelta(days=5) if have < 60 else timedelta(minutes=15))
                bars = self.market.minute_bars(sym, bar_start, now)
                if bars:
                    self.bar_store.update(sym, bars, now)

            if self.risk_filter.needs_refresh(now):
                bg_retry_after = float(getattr(self, "_llm_bg_retry_after", 0.0) or 0.0)
                if pulse_mode and not getattr(self, "_llm_bg_running", False) and time.monotonic() >= bg_retry_after:
                    # 秒级短线引擎：后台线程非阻塞刷新新闻/LLM 风险灯，绝不阻塞 1s~2s 主交易循环，且补全审计日志与失败退避
                    import threading as _th

                    self._llm_bg_running = True

                    def _bg_llm_refresh() -> None:
                        ref_t = self._clock()
                        try:
                            refreshed = self.risk_filter.refresh(self.settings.universe, ref_t)
                            is_ok = self.risk_filter.is_fresh(ref_t)
                            err_txt = getattr(self.risk_filter, "_last_error", "")
                            if not is_ok:
                                self._llm_bg_retry_after = time.monotonic() + 60.0
                            else:
                                self._llm_bg_retry_after = 0.0
                            self.journal.record(
                                "llm",
                                {
                                    "mode": self.mode,
                                    "background": True,
                                    "fresh": is_ok,
                                    "error": err_txt,
                                    "counts": {
                                        light: sum(1 for a in refreshed.values() if a.light == light)
                                        for light in ("green", "yellow", "red")
                                    },
                                },
                                now=ref_t,
                            )
                        except Exception as llm_err:  # noqa: BLE001
                            self._llm_bg_retry_after = time.monotonic() + 60.0
                            logger.warning("秒级引擎后台 LLM 风险刷新异常（60s 后重试）：%s", llm_err)
                            self.journal.record(
                                "llm",
                                {
                                    "mode": self.mode,
                                    "background": True,
                                    "fresh": False,
                                    "error": sanitize_text(f"{type(llm_err).__name__}: {llm_err}"),
                                    "counts": {"green": 0, "yellow": 0, "red": 0},
                                },
                                now=ref_t,
                            )
                        finally:
                            self._llm_bg_running = False

                    _th.Thread(target=_bg_llm_refresh, daemon=True, name="pulse-llm-bg").start()
                elif not pulse_mode:
                    t_llm = time.monotonic()
                    try:
                        refreshed = self.risk_filter.refresh(self.settings.universe, now)
                        self.journal.record(
                            "llm",
                            {
                                "mode": self.mode,
                                "fresh": self.risk_filter.is_fresh(now),
                                "error": getattr(self.risk_filter, "_last_error", ""),
                                "counts": {
                                    light: sum(1 for a in refreshed.values() if a.light == light)
                                    for light in ("green", "yellow", "red")
                                },
                            },
                            now=now,
                        )
                    except Exception as llm_err:  # noqa: BLE001
                        logger.warning("LLM 风险刷新异常（不阻断持仓风控与平仓）：%s", llm_err)
                        self.journal.record(
                            "llm",
                            {
                                "mode": self.mode,
                                "fresh": False,
                                "error": sanitize_text(f"{type(llm_err).__name__}: {llm_err}"),
                                "counts": {"green": 0, "yellow": 0, "red": 0},
                            },
                            now=now,
                        )
                    # 若外部新闻/LLM 刷新耗时较长，重新拉取最新盘口并同步当前时钟，避免旧 now 减去新报价产生负数 age 误拦下单
                    if time.monotonic() - t_llm > 2.0:
                        quotes = self.market.quotes(quote_syms)
                        self._cache_quotes(quotes)
                        now = self._clock()

            positions = self.broker.positions()
            open_orders = self.broker.open_orders()
            cash = self.broker.available_cash() if hasattr(self.broker, "available_cash") else self.broker.cash()
            stopped_out = self.broker.stopped_out_symbols() if hasattr(self.broker, "stopped_out_symbols") else set()

            llm_fresh = self.risk_filter.is_fresh(now)
            llm_lights = {sym: self.risk_filter.light_for(sym, now) for sym in self.settings.universe}
            risk_state = self._refresh_risk_state(now, kill_active, llm_fresh, llm_lights, quotes=quotes)

            exit_intents: list[tuple[OrderIntent, bool]] = []
            entry_intents: list[tuple[float, OrderIntent]] = []
            self._last_signals = dict(urgent_signals)

            if pulse_mode:
                exit_intents, entry_intents, pulse_signals = execute_intraday_pulse_intents(
                    self, now, quotes, positions, open_orders, cash, stopped_out, llm_lights, llm_fresh
                )
                self._last_signals = {**pulse_signals, **urgent_signals}
                risk_state = self._refresh_risk_state(now, kill_active, llm_fresh, llm_lights, quotes=quotes)
            elif alpha_mode:
                t_intent = time.monotonic()
                exit_intents, entry_intents, alpha_signals = self._alpha_swing_intents(
                    now, quotes, positions, open_orders, cash, stopped_out, llm_lights, llm_fresh
                )
                self._last_signals = {**alpha_signals, **urgent_signals}
                if (exit_intents or entry_intents) and (time.monotonic() - t_intent > 2.0):
                    quotes = self.market.quotes(quote_syms)
                    self._cache_quotes(quotes)
                    now = self._clock()
                    exit_intents = [
                        (replace(it, quote=quotes.get(it.symbol, it.quote)), flg)
                        for it, flg in exit_intents
                    ]
                    entry_intents = [
                        (st, replace(it, quote=quotes.get(it.symbol, it.quote)))
                        for st, it in entry_intents
                    ]
                risk_state = self._refresh_risk_state(now, kill_active, llm_fresh, llm_lights, quotes=quotes)
            elif not intraday:
                t_intent = time.monotonic()
                exit_intents, entry_intents, swing_signals = self._swing_intents(
                    now, quotes, positions, open_orders, cash, stopped_out, llm_lights, llm_fresh
                )
                self._last_signals = {**urgent_signals, **swing_signals}
                if (exit_intents or entry_intents) and (time.monotonic() - t_intent > 2.0):
                    quotes = self.market.quotes(quote_syms)
                    self._cache_quotes(quotes)
                    now = self._clock()
                    exit_intents = [
                        (replace(it, quote=quotes.get(it.symbol, it.quote)), flg)
                        for it, flg in exit_intents
                    ]
                    entry_intents = [
                        (st, replace(it, quote=quotes.get(it.symbol, it.quote)))
                        for st, it in entry_intents
                    ]
                    risk_state = self._refresh_risk_state(now, kill_active, llm_fresh, llm_lights, quotes=quotes)

            for sym in (self.settings.universe if intraday else ()):
                if sym in urgent_signals:
                    continue
                pos = positions.get(sym)
                closed = self.bar_store.closed_bars(sym, now)
                signal = self.strategy.evaluate(
                    sym,
                    closed,
                    now,
                    settings=self.settings,
                    position=pos,
                    available_cash=cash,
                    llm_light=llm_lights.get(sym, "missing"),
                    stopped_out_today=sym in stopped_out,
                )
                if signal is None:
                    self._last_signals[sym] = {"action": "HOLD", "reason": "观望"}
                    continue
                self._last_signals[sym] = {
                    "action": signal.action,
                    "reason": signal.reason,
                    "strength": signal.strength,
                    "bar_time": signal.bar_time.isoformat(),
                }
                self.journal.record(
                    "signal",
                    {"symbol": sym, "action": signal.action, "reason": signal.reason},
                    now=now,
                )
                if signal.action == "SELL" and pos is not None:
                    exit_intents.append((
                        OrderIntent(
                            symbol=sym,
                            side="SELL",
                            quote=quotes.get(sym),
                            desired_quantity=pos.quantity,
                            reason=signal.reason,
                        ),
                        signal.stopped_out,
                    ))
                elif signal.action == "BUY" and not self.safe_paused:
                    entry_intents.append((
                        signal.strength,
                        OrderIntent(
                            symbol=sym,
                            side="BUY",
                            quote=quotes.get(sym),
                            desired_notional=signal.target_notional,
                            reason=signal.reason,
                        ),
                    ))

            # 出场优先执行（单笔保护性 SELL 若遇 BrokerError 记录错误并继续保护其余所有持仓）
            cycle_exit_error = ""
            for sym_u, u_meta in urgent_signals.items():
                if isinstance(u_meta, dict) and u_meta.get("error"):
                    cycle_exit_error = str(u_meta["error"])
            for intent, was_stopped in exit_intents:
                try:
                    self._execute_intent(intent, risk_state, now, stopped_out=was_stopped)
                except BrokerError as sell_err:
                    err_msg = sanitize_text(f"{type(sell_err).__name__}: {sell_err}")
                    cycle_exit_error = err_msg
                    logger.error("保护性卖出 %s 失败（继续执行其余持仓出场）：%s", intent.symbol, err_msg)
                    self.journal.record(
                        "error",
                        {
                            "mode": self.mode,
                            "symbol": intent.symbol,
                            "side": intent.side,
                            "stage": "exit_intent",
                            "message": err_msg,
                        },
                        now=now,
                    )
                risk_state = self._refresh_risk_state(now, kill_active, llm_fresh, llm_lights, quotes=quotes)

            # 再执行入场：信号强度高者优先，并按最新可用现金/模拟购买力钳制金额
            if not self.safe_paused:
                entry_intents.sort(key=lambda item: (-item[0], item[1].symbol))
                for _strength, intent in entry_intents:
                    if (
                        self.mode == "paper"
                        and self.settings.mode == "paper"
                        and risk_state.max_gross_leverage > 1.0 + 1e-9
                    ):
                        avail_cap = max(
                            0.0,
                            risk_state.equity * risk_state.max_gross_leverage
                            - risk_state.gross_position_notional
                            - risk_state.open_buy_notional,
                        )
                    else:
                        avail_cap = risk_state.cash
                    clamped = min(intent.desired_notional, avail_cap)
                    if clamped < intent.desired_notional:
                        intent = replace(
                            intent,
                            desired_notional=math.floor(clamped * 100 + 1e-9) / 100,
                        )
                    self._execute_intent(intent, risk_state, now, stopped_out=False)
                    risk_state = self._refresh_risk_state(now, kill_active, llm_fresh, llm_lights, quotes=quotes)

            self.consecutive_errors = 0
            self.safe_paused = False
            self._last_error = cycle_exit_error
            self._last_heartbeat_at = now
            self.journal.record(
                "loop",
                {
                    "mode": self.mode,
                    "cash": self.broker.cash(),
                    "positions": len(self.broker.positions()),
                    "open_orders": len(self.broker.open_orders()),
                    "kill_switch": kill_active,
                    "strategy_mode": self.settings.strategy_mode,
                },
                now=now,
            )
        except Exception as error:  # noqa: BLE001
            self.consecutive_errors += 1
            if self.consecutive_errors >= 5:
                self.safe_paused = True
            self._last_error = sanitize_text(f"{type(error).__name__}: {error}")
            self.journal.record(
                "error",
                {
                    "mode": self.mode,
                    "consecutive_errors": self.consecutive_errors,
                    "safe_paused": self.safe_paused,
                    "message": self._last_error,
                },
                now=now,
            )

        return self._write_status(
            now,
            quotes,
            kill_active,
            session_open=True,
            session_phase=session_phase,
        )

    def _read_swing_state(self) -> dict:
        try:
            data = json.loads(self.swing_state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _read_alpha_state(self) -> dict:
        try:
            data = json.loads(self.alpha_state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _load_daily_bars_cached(
        self,
        symbols: Sequence[str],
        now: datetime,
        today_et: str,
        history_days: int,
    ) -> dict[str, list[Bar]]:
        if self._cache_day != today_et:
            self._daily_bars_cache.clear()
            self._target_cache.clear()
            self._cache_day = today_et
        out: dict[str, list[Bar]] = {}
        for sym in symbols:
            key = (sym, today_et)
            if key not in self._daily_bars_cache:
                try:
                    raw = self.market.daily_bars(sym, now - timedelta(days=history_days), now)
                    closed = filter_closed_daily_bars(raw, now, is_crypto=is_crypto_symbol(sym))
                except Exception:  # noqa: BLE001
                    closed = []
                if closed:
                    self._daily_bars_cache[key] = closed
            out[sym] = self._daily_bars_cache.get(key, [])
        return out

    def _alpha_swing_intents(
        self,
        now: datetime,
        quotes: dict[str, Quote],
        positions: dict,
        open_orders: list,
        cash: float,
        stopped_out: set[str],
        llm_lights: dict[str, str],
        llm_fresh: bool = True,
    ) -> tuple[list[tuple[OrderIntent, bool]], list[tuple[float, OrderIntent]], dict[str, dict]]:
        return execute_alpha_swing_intents(
            self,
            now,
            quotes,
            positions,
            open_orders,
            cash,
            stopped_out,
            llm_lights,
            llm_fresh,
            slot_weights_fn=compute_normalized_slot_weights,
        )

    def _swing_targets(self, now: datetime, today_et: str, held: dict) -> dict[str, float]:
        return compute_swing_targets(self, now, today_et, held)

    def _swing_intents(
        self,
        now: datetime,
        quotes: dict[str, Quote],
        positions: dict,
        open_orders: list,
        cash: float,
        stopped_out: set[str],
        llm_lights: dict[str, str],
        llm_fresh: bool = True,
    ) -> tuple[list[tuple[OrderIntent, bool]], list[tuple[float, OrderIntent]], dict[str, dict]]:
        return execute_swing_intents(
            self,
            now,
            quotes,
            positions,
            open_orders,
            cash,
            stopped_out,
            llm_lights,
            llm_fresh,
        )

    def _refresh_risk_state(
        self,
        now: datetime,
        kill_active: bool,
        llm_fresh: bool,
        llm_lights: dict[str, str],
        quotes: dict[str, Quote] | None = None,
    ) -> RiskState:
        q_map = quotes or {}
        positions = self.broker.positions()
        open_orders = self.broker.open_orders()
        avail_cash = self.broker.available_cash() if hasattr(self.broker, "available_cash") else self.broker.cash()
        raw_cash = float(self.broker.cash())
        gross_pos = round(
            sum(
                p.quantity * (q_map[sym].mid if (sym in q_map and q_map[sym].mid > 0) else p.avg_price)
                for sym, p in positions.items()
                if p.quantity > 1e-6
            ),
            4,
        )
        account_equity = round(raw_cash + gross_pos, 4)
        broker_lev = float(self.broker.max_gross_leverage()) if hasattr(self.broker, "max_gross_leverage") else 1.0
        eff_lev = (
            broker_lev
            if (
                self.mode == "paper"
                and self.settings.mode == "paper"
                and self.settings.paper_calm_bull_margin_enabled
                and broker_lev > 1.0
            )
            else 1.0
        )
        orders_today = self.broker.orders_today() if hasattr(self.broker, "orders_today") else 0
        daily_pnl = self.broker.daily_pnl() if hasattr(self.broker, "daily_pnl") else 0.0
        return RiskState(
            now=now,
            kill_switch_active=kill_active,
            cash=avail_cash,
            positions=positions,
            open_orders=open_orders,
            orders_today=orders_today,
            daily_pnl=daily_pnl,
            llm_fresh=llm_fresh,
            llm_lights=llm_lights,
            max_gross_leverage=eff_lev,
            gross_position_notional=gross_pos,
            account_equity=account_equity,
        )

    def _execute_intent(
        self,
        intent: OrderIntent,
        state: RiskState,
        now: datetime,
        *,
        stopped_out: bool,
    ) -> None:
        decision = check_order(intent, state, self.settings)
        if isinstance(decision, Rejected):
            self._last_risk_reject = {
                "time": now.isoformat(),
                "symbol": decision.symbol,
                "side": decision.side,
                "reason": decision.reason,
            }
            self.journal.record(
                "risk_reject",
                {"symbol": decision.symbol, "side": decision.side, "reason": decision.reason},
                now=now,
            )
            return
        assert isinstance(decision, Approved)
        if self.mode == "live":
            vault = get_vault_for_secrets_path(self.secrets_path)
            if vault.is_enrolled() and vault.status().get("sealed"):
                self._last_risk_reject = {
                    "time": now.isoformat(),
                    "symbol": decision.symbol,
                    "side": decision.side,
                    "reason": "安全金库已加密封存，禁止实盘下单",
                }
                self.journal.record(
                    "risk_reject",
                    {"symbol": decision.symbol, "side": decision.side, "reason": "vault_sealed"},
                    now=now,
                )
                return
            cached_q = self._last_quotes.get(decision.symbol)
            ref_mid_price = (
                float(cached_q.mid)
                if (cached_q is not None and math.isfinite(cached_q.mid) and cached_q.mid > 0)
                else float(decision.limit_price)
            )
            ok_vel, vel_reason = self._velocity_breaker.check_and_record_order(
                decision.symbol,
                float(decision.limit_price),
                ref_mid_price,
                now=now.timestamp(),
                venue="tradfi",
            )
            if not ok_vel:
                if vault.is_enrolled():
                    vault.seal_and_zeroize(emergency=True, reason="tradfi_velocity_breaker")
                self.journal.record(
                    "risk_reject",
                    {"symbol": decision.symbol, "side": decision.side, "reason": vel_reason},
                    now=now,
                )
                return
        if self.mode == "paper" and self.dry_run_orders:
            self.journal.record(
                "dry_run_intent",
                {
                    "mode": self.mode,
                    "symbol": decision.symbol,
                    "side": decision.side,
                    "quantity": decision.quantity,
                    "limit_price": decision.limit_price,
                    "reason": intent.reason,
                },
                now=now,
            )
            return
        if decision.session_phase and decision.session_phase not in {"regular", "crypto_24_7"}:
            try:
                order_id = self.broker.submit_limit(
                    decision.symbol,
                    decision.side,
                    decision.quantity,
                    decision.limit_price,
                    session_phase=decision.session_phase,
                )
            except TypeError:
                order_id = self.broker.submit_limit(
                    decision.symbol,
                    decision.side,
                    decision.quantity,
                    decision.limit_price,
                )
        else:
            order_id = self.broker.submit_limit(
                decision.symbol,
                decision.side,
                decision.quantity,
                decision.limit_price,
            )
        if str(decision.side).upper() == "BUY":
            self._last_risk_reject = None
        if str(decision.side).upper() == "SELL" and self.settings.strategy_mode == "intraday_pulse":
            from quant_system.tradfi_kernel.intraday_pulse_engine import PulseParams

            pp = PulseParams()
            if stopped_out:
                cd_map: dict[str, float] = getattr(self, "_pulse_stop_cooldown", None)
                if cd_map is None:
                    cd_map = {}
                    self._pulse_stop_cooldown = cd_map
                cd_map[decision.symbol] = max(cd_map.get(decision.symbol, 0.0), now.timestamp() + pp.cooldown_seconds_after_stop)
                sc_map: dict[str, int] = getattr(self, "_pulse_stopout_counts", None)
                if sc_map is None:
                    sc_map = {}
                    self._pulse_stopout_counts = sc_map
                if getattr(self, "_pulse_state_day", None) != now.astimezone(ET).strftime("%Y-%m-%d"):
                    sc_map.clear()
                    self._pulse_state_day = now.astimezone(ET).strftime("%Y-%m-%d")
                sc_map[decision.symbol] = max(sc_map.get(decision.symbol, 0), 1)
            else:
                ex_map: dict[str, float] = getattr(self, "_pulse_exit_cooldown", None)
                if ex_map is None:
                    ex_map = {}
                    self._pulse_exit_cooldown = ex_map
                ex_map[decision.symbol] = max(ex_map.get(decision.symbol, 0.0), now.timestamp() + pp.cooldown_seconds_after_exit)
        elif stopped_out and hasattr(self.broker, "mark_stopped_out"):
            self.broker.mark_stopped_out(decision.symbol)
        self.journal.record(
            "order",
            {
                "mode": self.mode,
                "order_id": order_id,
                "symbol": decision.symbol,
                "side": decision.side,
                "quantity": decision.quantity,
                "limit_price": decision.limit_price,
                "notional_usd": decision.notional_usd,
                "reason": decision.reason,
            },
            now=now,
        )
        # 秒级模拟盘零延迟闭环：在 intraday_pulse 模式下当秒立即用实时盘口完成撮合成交入账
        if (
            self.mode == "paper"
            and self.settings.strategy_mode == "intraday_pulse"
            and self._last_quotes
            and hasattr(self.broker, "sync")
        ):
            prev_fills = len(self.broker.fills()) if hasattr(self.broker, "fills") else 0
            self.broker.sync(self._last_quotes)
            if hasattr(self.broker, "fills"):
                for fill in self.broker.fills()[prev_fills:]:
                    self.journal.record("fill", fill, now=now)

    def _write_status(
        self,
        now: datetime,
        quotes: dict[str, Quote],
        kill_active: bool,
        *,
        session_open: bool,
        session_phase: str | None = None,
    ) -> dict:
        eff_quotes = {**self._last_quotes, **(quotes or {})}
        is_crypto_uni = any(is_crypto_symbol(x) for x in self.settings.universe)
        eff_phase = session_phase or ("crypto_24_7" if is_crypto_uni else us_session_phase(now))
        eff_session_mode = (
            "24_7"
            if is_crypto_uni
            else normalize_us_session_mode(getattr(self.settings, "us_session_mode", "regular"), default="regular")
        )
        try:
            positions = self.broker.positions()
            raw_cash = float(self.broker.cash())
            pos_payload: dict[str, dict] = {}
            pos_mv = 0.0
            for sym, pos in positions.items():
                q = eff_quotes.get(sym)
                if q is not None and math.isfinite(q.mid) and q.mid > 0:
                    sym_mv = pos.quantity * q.mid
                elif float(pos.market_value) > 0:
                    sym_mv = float(pos.market_value)
                else:
                    sym_mv = pos.quantity * float(pos.avg_price or 0.0)
                pos_mv += sym_mv
                pos_payload[sym] = {
                    "quantity": pos.quantity,
                    "avg_price": pos.avg_price,
                    "market_value": round(sym_mv, 4),
                }
            equity = raw_cash + pos_mv
            turbo_payload: dict | None = None
            if self._last_calm_bull_turbo:
                turbo_payload = dict(self._last_calm_bull_turbo)
                turbo_payload["actual_gross_ratio"] = round(pos_mv / max(equity, 1.0), 4)
                turbo_payload["margin_borrowed_usd"] = round(max(0.0, -raw_cash), 2)
                turbo_payload["margin_interest_paid"] = (
                    round(self.broker.margin_interest_paid(), 2)
                    if hasattr(self.broker, "margin_interest_paid")
                    else 0.0
                )
            payload = {
                "mode": self.mode,
                "strategy_mode": self.settings.strategy_mode,
                "updated_at": now.isoformat(),
                "updated_et": now.astimezone(ET).strftime("%Y-%m-%d %H:%M:%S ET"),
                "session_open": session_open,
                "session_phase": eff_phase,
                "us_session_mode": eff_session_mode,
                "kill_switch": kill_active,
                "safe_paused": self.safe_paused,
                "consecutive_errors": self.consecutive_errors,
                "last_error": self._last_error,
                "cash": round(raw_cash, 4),
                "equity": round(equity, 4),
                "daily_pnl": round(self.broker.daily_pnl(), 4) if hasattr(self.broker, "daily_pnl") else 0.0,
                "orders_today": self.broker.orders_today() if hasattr(self.broker, "orders_today") else 0,
                "max_orders_per_day": int(self.settings.max_orders_per_day),
                "last_risk_reject": self._last_risk_reject,
                "positions": pos_payload,
                "open_orders": [
                    {
                        "order_id": o.order_id,
                        "symbol": o.symbol,
                        "side": o.side,
                        "quantity": o.quantity,
                        "limit_price": o.limit_price,
                        "status": o.status,
                    }
                    for o in self.broker.open_orders()
                ],
                "signals": self._last_signals,
                "llm": self.risk_filter.snapshot(now),
                "vol_signal": self._last_vol_signal or None,
                "ml_model": self._last_ml_info or None,
                "calm_bull_turbo": turbo_payload,
                "experimental_v45": self._last_experimental_v45 or None,
            }
        except Exception as err:  # noqa: BLE001
            logger.warning("构建运行状态快照异常：%s", err)
            payload = {
                "mode": self.mode,
                "strategy_mode": self.settings.strategy_mode,
                "updated_at": now.isoformat(),
                "updated_et": now.astimezone(ET).strftime("%Y-%m-%d %H:%M:%S ET"),
                "session_open": session_open,
                "session_phase": eff_phase,
                "us_session_mode": eff_session_mode,
                "kill_switch": kill_active,
                "safe_paused": self.safe_paused,
                "consecutive_errors": self.consecutive_errors,
                "last_error": self._last_error or sanitize_text(f"{type(err).__name__}: {err}"),
                "cash": 0.0,
                "equity": 0.0,
                "daily_pnl": 0.0,
                "positions": {},
                "open_orders": [],
                "signals": self._last_signals,
                "llm": None,
                "vol_signal": self._last_vol_signal or None,
                "ml_model": self._last_ml_info or None,
                "calm_bull_turbo": None,
                "experimental_v45": self._last_experimental_v45 or None,
            }
        try:
            atomic_write_json(self.status_path, payload)
        except Exception as err:  # noqa: BLE001
            logger.warning("写入状态文件 %s 失败（守护进程继续运行）：%s", self.status_path, err)
        return payload


def format_startup_banner(
    *,
    mode: str,
    venue: str,
    market_track: str,
    strategy_mode: str,
    capital_usd: float,
    loop_seconds: int,
    llm_enabled: bool,
    llm_provider: str,
    llm_model: str,
) -> str:
    """生成 PrismQuant v0.11.0 引擎启动摘要，便于终端一目了然核对生效配置。"""
    mode_cn = "实盘" if mode == "live" else "模拟盘"
    track_cn = "7×24 加密现货" if market_track == "crypto_spot" else "美股常规证券"
    llm_desc = f"{llm_provider} / {llm_model}" if llm_enabled else "已关闭 (纯量化规则)"
    return "\n".join([
        "------------------------------------------------------------",
        f"  PrismQuant v0.11.0rc1 · {mode_cn}引擎已就绪",
        f"  渠道轨道 : {venue.upper()} ({track_cn})",
        f"  运行策略 : {strategy_mode} · 扫描周期 {int(loop_seconds)}s",
        f"  AI 网关  : {llm_desc}",
        f"  初始本金 : ${float(capital_usd):,.2f} · 看板 http://127.0.0.1:8770/",
        "------------------------------------------------------------",
    ])


def format_status_line(status: dict) -> str:
    """每个周期一行中文摘要，方便不看代码的人确认系统在正常工作。"""
    mode = "实盘" if status.get("mode") == "live" else "模拟盘"
    phase = str(status.get("session_phase") or "").strip().lower()
    s_mode = str(status.get("us_session_mode") or "").strip().lower()
    phase_labels = {
        "regular": "常规盘",
        "pre_market": "盘前",
        "after_hours": "盘后",
        "overnight": "夜盘",
        "maintenance": "清算维护",
        "crypto_24_7": "7×24",
    }
    if status.get("session_open"):
        p_txt = phase_labels.get(phase, "")
        m_tag = f"/{s_mode}" if (s_mode in {"23h", "extended"} and phase != "crypto_24_7") else ""
        sess = f"交易中({p_txt}{m_tag})" if p_txt else "交易中"
    else:
        sess = "休市(清算维护)" if phase == "maintenance" else "休市"
    kill = "｜⚠紧急停止已开启" if status.get("kill_switch") else ""
    err = f"｜连续异常{status.get('consecutive_errors')}次" if status.get("consecutive_errors") else ""
    paused = "｜已安全暂停" if status.get("safe_paused") else ""
    err_detail = f"（{str(status.get('last_error') or '')[:80]}）" if (status.get("consecutive_errors") and status.get("last_error")) else ""
    return (
        f"[{status.get('updated_et', '')}] {mode}/{status.get('strategy_mode', '')} {sess}"
        f"｜权益 ${float(status.get('equity', 0.0)):.2f}｜现金 ${float(status.get('cash', 0.0)):.2f}"
        f"｜持仓 {len(status.get('positions') or {})} 只｜挂单 {len(status.get('open_orders') or [])} 笔"
        f"{kill}{err}{paused}{err_detail}"
    )


def resolve_runner_lock_path(mode: str, venue: str, *, is_crypto_track: bool = False) -> Path:
    """统一计算实盘与模拟盘单实例文件锁路径（与 run_crypto_paper_daemon 共享同一加密模拟锁）。"""
    clean_venue = str(venue or "schwab").strip().lower()
    if str(mode or "").strip().lower() == "live":
        return Path(LIVE_DIR) / f"live_{clean_venue}.lock"
    if is_crypto_track:
        from quant_system.prism_core.alpha_x.crypto_runner import crypto_paper_lock_path

        return crypto_paper_lock_path(clean_venue, base_lock_path=PAPER_LOCK_PATH)
    return Path(PAPER_LOCK_PATH)


def _acquire_single_instance_lock(lock_path: Path):
    """基于跨平台 FileLock 获取进程级独占文件锁，防止双开模拟盘或实盘进程互相污染账本或重复发单。"""
    stack = contextlib.ExitStack()
    try:
        stack.enter_context(FileLock(lock_path, timeout_s=0.1, poll_s=0.01))
    except (TimeoutError, OSError):
        stack.close()
        return None
    return stack


def _release_single_instance_lock(fh) -> None:
    if fh is None:
        return
    if isinstance(fh, contextlib.ExitStack):
        fh.close()
        return
    try:
        fh.seek(0)
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    except OSError:
        pass
    finally:
        try:
            fh.close()
        except OSError:
            pass


def should_hot_reload_paper(
    *,
    mode: str,
    fake_data: bool,
    once: bool,
    pinned_venue: str | None,
    pinned_strategy: str | None,
    custom_settings: Settings | None,
    current_venue: str,
    current_strategy: str,
    latest_venue: str,
    latest_strategy: str,
    current_crypto_exec_mode: str = "",
    latest_crypto_exec_mode: str = "",
    current_llm_sig: tuple[object, ...] = (),
    latest_llm_sig: tuple[object, ...] = (),
    current_session_sig: tuple[object, ...] = (),
    latest_session_sig: tuple[object, ...] = (),
) -> bool:
    """判断模拟盘是否应在检测到网页配置变更后自动无感热切渠道/策略/AI模型/美股时段（实盘永久禁止）。"""
    if mode != "paper" or fake_data or once or custom_settings is not None:
        return False
    if not pinned_venue and latest_venue and latest_venue != current_venue:
        return True
    if not pinned_strategy and latest_strategy and latest_strategy != current_strategy:
        return True
    if (
        not pinned_strategy
        and current_crypto_exec_mode
        and latest_crypto_exec_mode
        and current_crypto_exec_mode != latest_crypto_exec_mode
    ):
        return True
    if current_llm_sig and latest_llm_sig and current_llm_sig != latest_llm_sig:
        return True
    if current_session_sig and latest_session_sig and current_session_sig != latest_session_sig:
        return True
    return False


def _resolve_sidecar_crypto_venue(rt_cfg: object) -> str:
    """在主守护切换至传统金融时，挑选需要保持 7×24 伴生盯市的加密永续渠道。"""
    from quant_system.io_utils import safe_read_json
    from quant_system.paths import crypto_alpha_state_path
    from quant_system.runtime_config import CRYPTO_VENUE_IDS

    candidates = ("binance", "bybit", "okx", *sorted(v for v in CRYPTO_VENUE_IDS if v not in {"binance", "bybit", "okx"}))
    first_existing = ""
    for vid in candidates:
        sp = crypto_alpha_state_path(vid)
        if sp.is_file():
            if not first_existing:
                first_existing = vid
            raw = safe_read_json(sp, default=None)
            if isinstance(raw, dict) and (raw.get("positions") or {}):
                return vid
    if first_existing:
        return first_existing
    if str(getattr(rt_cfg, "crypto_exec_mode", "") or "").strip().lower() == "usdm_futures":
        return "binance"
    return ""


def _resolve_sidecar_crypto_targets(
    rt_cfg: object,
    *,
    exclude_venue: str = "",
    include_idle_existing: bool = True,
) -> list[tuple[str, str]]:
    """解析需要后台并行守护的加密交易所与执行轨道列表 [(venue_id, exec_mode), ...]。"""
    from quant_system.io_utils import safe_read_json
    from quant_system.paths import crypto_alpha_state_path

    excl = str(exclude_venue or "").strip().lower()
    pref_mode = str(getattr(rt_cfg, "crypto_exec_mode", "usdm_futures") or "usdm_futures").strip().lower()
    if pref_mode not in {"usdm_futures", "spot"}:
        pref_mode = "usdm_futures"

    targets: list[tuple[str, str]] = []
    seen_venues: set[str] = set()
    existing_idle: list[tuple[str, str]] = []

    from quant_system.runtime_config import CRYPTO_VENUE_IDS

    ordered_crypto = ("binance", "bybit", "okx", *sorted(v for v in CRYPTO_VENUE_IDS if v not in {"binance", "bybit", "okx"}))
    for vid in ordered_crypto:
        if vid == excl:
            continue
        try:
            sp = crypto_alpha_state_path(vid)
        except KeyError:
            continue
        spot_lp = PAPER_LEDGER_PATH.parents[1] / f"crypto_{vid}" / "paper" / "ledger.json"

        has_perp_pos = False
        has_perp_file = sp.is_file()
        if has_perp_file:
            raw = safe_read_json(sp, default=None)
            if isinstance(raw, dict) and (raw.get("positions") or {}):
                has_perp_pos = True

        has_spot_pos = False
        has_spot_file = spot_lp.is_file()
        if has_spot_file:
            sraw = safe_read_json(spot_lp, default=None)
            if isinstance(sraw, dict) and (sraw.get("positions") or {}):
                has_spot_pos = True

        if has_perp_pos:
            targets.append((vid, "usdm_futures"))
            seen_venues.add(vid)
        elif has_spot_pos:
            targets.append((vid, "spot"))
            seen_venues.add(vid)
        elif include_idle_existing:
            if pref_mode == "spot" and has_spot_file:
                existing_idle.append((vid, "spot"))
            elif has_perp_file:
                existing_idle.append((vid, "usdm_futures"))
            elif has_spot_file:
                existing_idle.append((vid, "spot"))

    if include_idle_existing:
        for vid, mode_s in existing_idle:
            if vid not in seen_venues:
                targets.append((vid, mode_s))
                seen_venues.add(vid)
        if not targets and not excl:
            targets.append(("binance", pref_mode))

    return targets


def _resolve_sidecar_tradfi_venue(rt_cfg: object) -> str:
    """在主守护位于加密渠道时，选取后台并行守护的美股模拟盘券商（支持全部传统美股券商）。"""
    from quant_system.runtime_config import is_tradfi_venue

    cur_v = str(getattr(rt_cfg, "venue", "") or "").strip().lower()
    if is_tradfi_venue(cur_v):
        return cur_v
    ibkr_host = str(getattr(rt_cfg, "ibkr_host", "") or "").strip()
    if bool(getattr(rt_cfg, "ibkr_enabled", False)) and ibkr_host:
        return "ibkr"
    return "schwab"


def _start_crypto_alpha_x_sidecar(
    *,
    stop_event: threading.Event,
    rt_cfg: object,
    venue_id: str | None = None,
) -> threading.Thread | None:
    """启动加密 Alpha-X 后台伴生守护线程，确保跨渠道切换期间 7×24 杠杆持仓永不裸奔。"""
    from quant_system.runtime_config import is_crypto_venue

    cry_venue = str(venue_id or _resolve_sidecar_crypto_venue(rt_cfg) or "").strip().lower()
    if not is_crypto_venue(cry_venue):
        return None
    c_lock_path = resolve_runner_lock_path("paper", cry_venue, is_crypto_track=True)
    lock_ready = threading.Event()
    lock_ok = {"acquired": False}

    def _worker() -> None:
        c_lock_fh = _acquire_single_instance_lock(c_lock_path)
        lock_ok["acquired"] = c_lock_fh is not None
        lock_ready.set()
        if c_lock_fh is None:
            return
        from quant_system.crypto_derivs.omni_scanner import scan_crypto_omni_matrix
        from quant_system.prism_core.alpha_x.crypto_runner import (
            run_alpha_x_cycle,
            step_ws_fast_positions,
        )
        from quant_system.prism_core.exchanges.registry import get_exchange_profile
        from quant_system.prism_core.realtime.ws_stream import get_realtime_feed
        from quant_system.runtime_config import MICRO_CHALLENGE_UNIVERSE, load_runtime_config

        c_root = PAPER_LEDGER_PATH.parents[1] / f"crypto_{cry_venue}"
        c_status_path = c_root / "status.json"
        ws_feed = None
        if bool(getattr(rt_cfg, "crypto_ws_fast_mode", True)):
            try:
                ws_feed = get_realtime_feed(cry_venue, MICRO_CHALLENGE_UNIVERSE, auto_start=True)
            except Exception:  # noqa: BLE001
                ws_feed = None

        print(
            f"[双域并行守护] 传统金融运行中，后台伴生线程持续守护 {cry_venue.upper()} Alpha-X 7×24 合约盯市与风控",
            flush=True,
        )
        cycle_idx = 0
        try:
            prof = get_exchange_profile(cry_venue)
            pools_to_keep = ["crypto_major"]
            if bool(getattr(prof, "supports_tradfi_perps", False)):
                pools_to_keep.append("tradfi_perps")
            if cry_venue == "binance":
                pools_to_keep.append("binance_alpha")
        except Exception:  # noqa: BLE001
            pools_to_keep = ["crypto_major"]

        try:
            while not stop_event.is_set():
                try:
                    ax_res = run_alpha_x_cycle(
                        venue_id=cry_venue,
                        allow_live_execution=False,
                    )
                    ax_st = ax_res["state"]
                    ax_att = ax_res["attribution"]
                    ax_strat = str(ax_res.get("strategy_mode") or "prism_alpha_x")
                    now_utc = datetime.now(timezone.utc)
                    _atomic_write_json(
                        c_status_path,
                        {
                            "mode": ax_res.get("execution_mode", "paper"),
                            "strategy_mode": ax_strat,
                            "updated_at": now_utc.isoformat(),
                            "updated_et": now_utc.strftime("%Y-%m-%d %H:%M:%S UTC"),
                            "session_open": True,
                            "kill_switch": bool(ax_res.get("kill_switch")),
                            "safe_paused": False,
                            "consecutive_errors": 0,
                            "last_error": "",
                            "cash": float(ax_st.get("available_balance_usd") or 0.0),
                            "equity": float(ax_st.get("equity_usd") or 0.0),
                            "daily_pnl": float(ax_st.get("realized_pnl_usd") or 0.0)
                            + float(ax_st.get("unrealized_pnl_usd") or 0.0),
                            "positions": ax_st.get("positions") or {},
                            "open_orders": [],
                            "signals": {
                                s["symbol"]: s["action"]
                                for s in (ax_st.get("last_signals") or [])
                                if "symbol" in s
                            },
                            "llm": {
                                "fresh": True,
                                "last_refresh_at": now_utc.isoformat(),
                                "last_error": "",
                                "lights": {},
                                "usage": {},
                            },
                        },
                    )
                    tag_lbl = "纯数学CTA" if ax_strat == "pure_math_cta" else "Alpha-X"
                    print(
                        f"[伴生 {tag_lbl} {cry_venue.upper()}] 净值=${float(ax_st.get('equity_usd') or 0.0):.2f} "
                        f"({float(ax_att.get('total_return_pct') or 0.0):+.2f}%) | "
                        f"实时回撤={float(ax_st.get('current_drawdown_pct') or 0.0):.2f}% | "
                        f"持仓={len(ax_st.get('positions') or {})}",
                        flush=True,
                    )
                except Exception as ax_err:  # noqa: BLE001
                    print(f"[伴生 Alpha-X 异常] {type(ax_err).__name__}: {ax_err}", flush=True)

                # 启动首轮及每 10 个周期（约 5 分钟）轮询只读保鲜扫描池，防止副池陈旧
                if (cycle_idx == 0 or cycle_idx % 10 == 0) and not stop_event.is_set():
                    target_pools = pools_to_keep if cycle_idx == 0 else [pools_to_keep[(cycle_idx // 10) % len(pools_to_keep)]]
                    for pm in target_pools:
                        if stop_event.is_set():
                            break
                        try:
                            scan_crypto_omni_matrix(venue=cry_venue, pool_mode=pm, use_llm=False, limit=12)
                        except Exception:  # noqa: BLE001
                            pass
                cycle_idx += 1

                for _ in range(30):
                    if stop_event.wait(1.0):
                        break
                    if ws_feed is not None:
                        try:
                            fast_res = step_ws_fast_positions(
                                cry_venue,
                                ws_feed,
                                allow_live_execution=False,
                            )
                            if fast_res.get("events"):
                                print(f"[伴生 WS 1s 快通道触发] {fast_res['events']}", flush=True)
                        except Exception:  # noqa: BLE001
                            pass
                # 周期末尾刷新 WS 开关配置（防无感禁用后继续持流）
                try:
                    cur_cfg = load_runtime_config()
                    if not cur_cfg.crypto_ws_fast_mode and ws_feed is not None:
                        ws_feed.stop()
                        ws_feed = None
                except Exception:  # noqa: BLE001
                    pass
        finally:
            # 保留健康 WS 单例供主循环或再次切换复用，严禁暴力 stop() 引发竞态断连；同线程释放 RLock
            _release_single_instance_lock(c_lock_fh)

    t = threading.Thread(target=_worker, name=f"alpha-x-sidecar-{cry_venue}", daemon=True)
    t.start()
    lock_ready.wait(timeout=2.0)
    return t if lock_ok["acquired"] else None


def _start_crypto_spot_sidecar(
    *,
    venue_id: str,
    stop_event: threading.Event,
    rt_cfg: object,
) -> threading.Thread | None:
    """启动加密现货模拟盘后台伴生线程（支持全部加密渠道），切回美股不再停摆。"""
    from quant_system.runtime_config import is_crypto_venue

    cry_venue = str(venue_id or "").strip().lower()
    if not is_crypto_venue(cry_venue):
        return None
    c_lock_path = resolve_runner_lock_path("paper", cry_venue, is_crypto_track=True)
    lock_ready = threading.Event()
    lock_ok = {"acquired": False}

    def _worker() -> None:
        c_lock_fh = _acquire_single_instance_lock(c_lock_path)
        lock_ok["acquired"] = c_lock_fh is not None
        lock_ready.set()
        if c_lock_fh is None:
            return
        from quant_system.llm.provider_gateway import UnifiedLLMClient
        from quant_system.runtime_config import apply_developer_overrides_to_settings
        from quant_system.venues.factory import create_venue_client

        try:
            eff_s = str(getattr(rt_cfg, "strategy_mode", "alpha_stock_swing") or "alpha_stock_swing")
            if eff_s not in {"core_index", "alpha_stock_swing"}:
                eff_s = "alpha_stock_swing"
            cap = float(getattr(rt_cfg, "crypto_paper_capital_usd", 10_000.0) or 10_000.0)
            cfg = settings_for_strategy(eff_s, capital_usd=cap, mode="paper")
            c_uni = tuple(getattr(rt_cfg, "crypto_universe", ()) or ("BTCUSDT", "ETHUSDT"))
            crypto_uni = tuple(x for x in ("BTCUSDT", "ETHUSDT") if x in c_uni) or c_uni[:2] if eff_s == "core_index" else c_uni
            cfg = apply_developer_overrides_to_settings(cfg, rt_cfg)
            cfg = replace(
                cfg,
                universe=crypto_uni,
                max_positions=max(cfg.max_positions, 2) if eff_s == "core_index" else cfg.max_positions,
                allow_extended_hours_orders=True,
                allow_fractional=True,
                qty_decimals=6,
                max_spread_bps=max(cfg.max_spread_bps, 60.0),
                paper_calm_bull_margin_enabled=False,
                paper_max_gross_leverage=1.0,
            )
            c_root = PAPER_LEDGER_PATH.parents[1] / f"crypto_{cry_venue}"
            client = create_venue_client(cry_venue, rt_cfg)
            llm_client = UnifiedLLMClient(rt_cfg, cap_usd=cfg.llm_cost_cap_usd)
            risk_filter = LLMRiskFilter(llm_client, settings=cfg, enabled=bool(getattr(rt_cfg, "llm_enabled", False)))
            broker = PaperBroker(
                c_root / "paper" / "ledger.json",
                initial_capital=cfg.capital_usd,
                max_gross_leverage=1.0,
                margin_rate_annual=cfg.paper_margin_rate_annual,
                fee_bps=10.0,
            )
            sub_runner = TradingRunner(
                mode="paper",
                broker=broker,
                market_client=client,
                risk_filter=risk_filter,
                settings=cfg,
                journal=Journal(c_root / "logs"),
                status_path=c_root / "status.json",
                kill_switch_path=KILL_SWITCH_PATH,
                swing_state_path=c_root / "swing_state.json",
                alpha_state_path=c_root / "alpha_state.json",
                vol_monitor=LiveVolMonitor(allow_network=True),
                alpha_overrides=getattr(rt_cfg, "strategy_overrides", None),
                dry_run_orders=bool(getattr(rt_cfg, "dry_run_orders", False)),
            )
            print(f"[双域并行守护] 后台伴生线程持续守护 {cry_venue.upper()} 现货模拟盘 ({eff_s})", flush=True)
            while not stop_event.is_set():
                try:
                    sub_runner.run_cycle(force_active=False)
                except Exception as err:  # noqa: BLE001
                    print(f"[伴生现货 {cry_venue.upper()} 异常] {type(err).__name__}: {err}", flush=True)
                sleep_s = max(15, int(cfg.loop_seconds))
                for _ in range(sleep_s):
                    if stop_event.wait(1.0):
                        break
        finally:
            _release_single_instance_lock(c_lock_fh)

    t = threading.Thread(target=_worker, name=f"crypto-spot-sidecar-{cry_venue}", daemon=True)
    t.start()
    lock_ready.wait(timeout=2.0)
    return t if lock_ok["acquired"] else None


def _start_tradfi_paper_sidecar(
    *,
    stop_event: threading.Event,
    rt_cfg: object,
) -> threading.Thread | None:
    """在主守护位于加密渠道时，后台并行守护传统美股模拟盘（嘉信/盈透），美股开盘绝不漏单。"""
    tf_venue = _resolve_sidecar_tradfi_venue(rt_cfg)
    tf_lock_path = resolve_runner_lock_path("paper", tf_venue, is_crypto_track=False)
    lock_ready = threading.Event()
    lock_ok = {"acquired": False}

    def _worker() -> None:
        tf_lock_fh = _acquire_single_instance_lock(tf_lock_path)
        lock_ok["acquired"] = tf_lock_fh is not None
        lock_ready.set()
        if tf_lock_fh is None:
            return
        from quant_system.llm.provider_gateway import UnifiedLLMClient
        from quant_system.runtime_config import apply_developer_overrides_to_settings

        try:
            eff_s = str(getattr(rt_cfg, "strategy_mode", DEFAULT_STRATEGY_MODE) or DEFAULT_STRATEGY_MODE)
            paper_cap = float(getattr(rt_cfg, "paper_capital_usd", PAPER_DEFAULT_CAPITAL_USD) or PAPER_DEFAULT_CAPITAL_USD)
            cfg = settings_for_strategy(eff_s, capital_usd=paper_cap, mode="paper")
            cfg = apply_developer_overrides_to_settings(cfg, rt_cfg)
            if tf_venue == "schwab":
                from quant_system.broker.schwab_client import SchwabClient

                client = SchwabClient()
            else:
                from quant_system.venues.factory import create_venue_client

                client = create_venue_client(tf_venue, rt_cfg)
            llm_client = UnifiedLLMClient(rt_cfg, cap_usd=cfg.llm_cost_cap_usd)
            risk_filter = LLMRiskFilter(llm_client, settings=cfg, enabled=bool(getattr(rt_cfg, "llm_enabled", False)))
            broker = PaperBroker(
                PAPER_LEDGER_PATH,
                initial_capital=cfg.capital_usd,
                max_gross_leverage=(
                    cfg.paper_max_gross_leverage if cfg.paper_calm_bull_margin_enabled else 1.0
                ),
                margin_rate_annual=cfg.paper_margin_rate_annual,
                fee_bps=0.0,
                extended_extra_slip_bps=cfg.extended_paper_extra_slip_bps,
                overnight_extra_slip_bps=cfg.overnight_paper_extra_slip_bps,
            )
            tf_runner = TradingRunner(
                mode="paper",
                broker=broker,
                market_client=client,
                risk_filter=risk_filter,
                settings=cfg,
                journal=Journal(LOGS_DIR),
                status_path=STATUS_PATH,
                kill_switch_path=KILL_SWITCH_PATH,
                swing_state_path=SWING_STATE_PATH,
                alpha_state_path=ALPHA_STATE_PATH,
                vol_monitor=LiveVolMonitor(allow_network=True),
                alpha_overrides=getattr(rt_cfg, "strategy_overrides", None),
                dry_run_orders=bool(getattr(rt_cfg, "dry_run_orders", False)),
            )
            print(
                f"[双域并行守护] 加密渠道运行中，后台伴生线程持续守护美股 {tf_venue.upper()} ({eff_s})",
                flush=True,
            )
            while not stop_event.is_set():
                sess_open = False
                try:
                    st = tf_runner.run_cycle(force_active=False)
                    sess_open = bool((st or {}).get("session_open"))
                except Exception as err:  # noqa: BLE001
                    print(f"[伴生美股 {tf_venue.upper()} 异常] {type(err).__name__}: {err}", flush=True)
                # 美股休市时降频至 10s 心跳省 CPU，开盘期间严格按策略周期运行
                wait_sec = max(1, int(cfg.loop_seconds)) if sess_open else 10
                for _ in range(wait_sec):
                    if stop_event.wait(1.0):
                        break
        finally:
            _release_single_instance_lock(tf_lock_fh)

    t = threading.Thread(target=_worker, name=f"tradfi-sidecar-{tf_venue}", daemon=True)
    t.start()
    lock_ready.wait(timeout=2.0)
    return t if lock_ok["acquired"] else None


def _should_skip_crypto_sidecars(*, services_path: Path | None = None) -> bool:
    """若显式禁用或独立 crypto_paper 服务已处于 running，跳过在美股 paper 进程里拉起重复加密 sidecar。"""
    if str(os.environ.get("PRISMQUANT_DISABLE_PAPER_SIDECAR", "")).strip().lower() in {"1", "true", "yes", "on"}:
        return True
    if services_path is None:
        # 防止在实机运行中的 pytest 单测（未隔离 STATUS_PATH 时）被宿主机生产 services.json 污染
        if os.environ.get("PYTEST_CURRENT_TEST") and Path(STATUS_PATH) == Path(_DEFAULT_STATUS_PATH):
            return False
        svc_file = Path(STATUS_PATH).parent / "services.json"
    else:
        svc_file = Path(services_path)
    if not svc_file.is_file():
        return False
    try:
        raw = json.loads(svc_file.read_text(encoding="utf-8"))
        services = raw.get("services") if isinstance(raw, dict) else None
        cp = services.get("crypto_paper") if isinstance(services, dict) else None
        if not isinstance(cp, dict):
            return False
        if str(cp.get("status") or "").strip().lower() != "running":
            return False
        pid = cp.get("pid")
        if pid is None or pid == "":
            return True
        from quant_system.ops.init_supervisor import pid_alive

        return pid_alive(pid)
    except Exception:  # noqa: BLE001
        return False


def _attach_parallel_sidecars(
    stack: contextlib.ExitStack,
    *,
    current_venue: str,
    is_crypto_track: bool,
    rt_cfg: object,
) -> list[threading.Thread]:
    """统一挂载全渠道双向伴生守护线程，并通过 ExitStack 确保热切换前优雅释放全部文件锁。"""
    started: list[threading.Thread] = []
    stop_ev = threading.Event()

    if is_crypto_track:
        # 加密主循环期间：同步挂载传统美股伴生 + 另两个有活跃持仓的加密交易所伴生
        tf_th = _start_tradfi_paper_sidecar(stop_event=stop_ev, rt_cfg=rt_cfg)
        if tf_th is not None:
            started.append(tf_th)
        for vid, exec_m in _resolve_sidecar_crypto_targets(
            rt_cfg,
            exclude_venue=current_venue,
            include_idle_existing=False,
        ):
            th = (
                _start_crypto_spot_sidecar(venue_id=vid, stop_event=stop_ev, rt_cfg=rt_cfg)
                if exec_m == "spot"
                else _start_crypto_alpha_x_sidecar(stop_event=stop_ev, rt_cfg=rt_cfg, venue_id=vid)
            )
            if th is not None:
                started.append(th)
    elif _should_skip_crypto_sidecars():
        logger.info("检测到独立 crypto_paper 服务运行中或已设置 PRISMQUANT_DISABLE_PAPER_SIDECAR，跳过隐式加密 sidecar。")
    else:
        # 传统美股主循环期间：同步守护所有活跃加密交易所（覆盖 binance / bybit / okx 永续与现货）
        for vid, exec_m in _resolve_sidecar_crypto_targets(
            rt_cfg,
            exclude_venue="",
            include_idle_existing=True,
        ):
            th = (
                _start_crypto_spot_sidecar(venue_id=vid, stop_event=stop_ev, rt_cfg=rt_cfg)
                if exec_m == "spot"
                else _start_crypto_alpha_x_sidecar(stop_event=stop_ev, rt_cfg=rt_cfg, venue_id=vid)
            )
            if th is not None:
                started.append(th)

    if started:
        def _stop_all(ev: threading.Event = stop_ev, threads: list[threading.Thread] = started) -> None:
            ev.set()
            deadline = time.monotonic() + 20.0
            for th in threads:
                rem = max(0.5, deadline - time.monotonic())
                th.join(timeout=rem)

        stack.callback(_stop_all)
    return started


def _acquire_lock_with_handoff(lock_path: Path, *, is_hot_reload: bool) -> Any:
    """获取单实例文件锁；热切换场景允许等待同进程伴生线程优雅收尾释放锁（最多 25s），防自杀。"""
    fh = _acquire_single_instance_lock(lock_path)
    if fh is not None or not is_hot_reload:
        return fh
    deadline = time.monotonic() + 25.0
    while time.monotonic() < deadline:
        time.sleep(0.25)
        fh = _acquire_single_instance_lock(lock_path)
        if fh is not None:
            return fh
    return None


def run(
    mode: str = "paper",
    *,
    once: bool = False,
    fake_data: bool = False,
    strategy: str | None = None,
    settings: Settings | None = None,
    capital_usd: float | None = None,
    venue: str | None = None,
) -> int:
    if mode not in {"paper", "live"}:
        raise ValueError(f"不支持的运行模式：{mode}")

    from quant_system.runtime_config import (
        VENUE_PRESETS,
        UserRuntimeConfig,
        apply_developer_overrides_to_settings,
        load_runtime_config,
    )
    from quant_system.strategy.registry import STRATEGY_REGISTRY

    hot_reloaded = False
    while True:
        rt_cfg = UserRuntimeConfig() if fake_data else load_runtime_config()
        eff_venue = (venue or rt_cfg.venue or "schwab").strip().lower()
        if eff_venue not in VENUE_PRESETS:
            eff_venue = "schwab"
        is_crypto_track = VENUE_PRESETS[eff_venue]["market_track"] == "crypto_spot"
        eff_crypto_exec_mode = str(rt_cfg.crypto_exec_mode or "spot").strip().lower() if is_crypto_track else ""

        lock_path = resolve_runner_lock_path(mode, eff_venue, is_crypto_track=is_crypto_track)
        lock_fh = None
        if not fake_data and (mode == "live" or not once):
            lock_fh = _acquire_lock_with_handoff(lock_path, is_hot_reload=hot_reloaded)
            if lock_fh is None:
                mode_label = "实盘" if mode == "live" else "模拟盘"
                print(f"检测到已有同渠道{mode_label}进程正在运行，已拒绝重复启动。", flush=True)
                return 2
        hot_reloaded = False

        # 当处于加密渠道且选定 USDⓈ-M 永续合约模式时，主守护进程自动驱动 PrismCore Alpha-X 双速微账户引擎
        if (
            mode == "paper"
            and not fake_data
            and is_crypto_track
            and eff_crypto_exec_mode == "usdm_futures"
            and strategy is None
            and settings is None
        ):
            from quant_system.prism_core.alpha_x.crypto_runner import (
                run_alpha_x_cycle,
                step_ws_fast_positions,
            )
            from quant_system.prism_core.realtime.ws_stream import get_realtime_feed
            from quant_system.runtime_config import MICRO_CHALLENGE_UNIVERSE

            c_root = PAPER_LEDGER_PATH.parents[1] / f"crypto_{eff_venue}"
            c_status_path = c_root / "status.json"
            c_journal = Journal(c_root / "logs")
            ws_feed = None
            if not once and rt_cfg.crypto_ws_fast_mode:
                try:
                    ws_feed = get_realtime_feed(eff_venue, MICRO_CHALLENGE_UNIVERSE, auto_start=True)
                except Exception:  # noqa: BLE001
                    ws_feed = None

            print(
                f"PrismCore Alpha-X [{eff_venue.upper()}] 已由主守护进程无缝接管 | "
                f"本金=${rt_cfg.crypto_paper_capital_usd:.2f} | 画像={rt_cfg.crypto_risk_profile} | 30s多周期+1s秒级WS盯市",
                flush=True,
            )
            reload_requested = False
            last_reload_check = time.monotonic()
            with contextlib.ExitStack() as ax_stack:
                ax_stack.callback(_release_single_instance_lock, lock_fh)
                if not once and venue is None:
                    _attach_parallel_sidecars(
                        ax_stack,
                        current_venue=eff_venue,
                        is_crypto_track=True,
                        rt_cfg=rt_cfg,
                    )
                try:
                    while True:
                        try:
                            ax_res = run_alpha_x_cycle(
                                venue_id=eff_venue,
                                allow_live_execution=False,
                            )
                            ax_st = ax_res["state"]
                            ax_att = ax_res["attribution"]
                            now_utc = datetime.now(timezone.utc)
                            _atomic_write_json(
                                c_status_path,
                                {
                                    "mode": ax_res.get("execution_mode", "paper"),
                                    "strategy_mode": "prism_alpha_x",
                                    "updated_at": now_utc.isoformat(),
                                    "updated_et": now_utc.strftime("%Y-%m-%d %H:%M:%S UTC"),
                                    "session_open": True,
                                    "kill_switch": bool(ax_res.get("kill_switch")),
                                    "safe_paused": False,
                                    "consecutive_errors": 0,
                                    "last_error": "",
                                    "cash": float(ax_st.get("available_balance_usd") or 0.0),
                                    "equity": float(ax_st.get("equity_usd") or 0.0),
                                    "daily_pnl": float(ax_st.get("realized_pnl_usd") or 0.0) + float(ax_st.get("unrealized_pnl_usd") or 0.0),
                                    "positions": ax_st.get("positions") or {},
                                    "open_orders": [],
                                    "signals": {s["symbol"]: s["action"] for s in (ax_st.get("last_signals") or []) if "symbol" in s},
                                    "llm": {"fresh": True, "last_refresh_at": now_utc.isoformat(), "last_error": "", "lights": {}, "usage": {}},
                                },
                            )
                            ws_lat = ws_feed.status().get("avg_latency_ms") if ws_feed else None
                            lat_txt = f"WS={ws_lat:.0f}ms" if isinstance(ws_lat, (int, float)) else "REST"
                            print(
                                f"[{ax_st.get('updated_utc')}] Alpha-X {eff_venue.upper()} ({lat_txt}) "
                                f"净值=${ax_st.get('equity_usd'):.2f} ({ax_att.get('total_return_pct'):+.2f}%) | "
                                f"持仓={len(ax_st.get('positions') or {})} | 闭环={ax_att.get('closed_trades_count')}笔",
                                flush=True,
                            )
                        except Exception as ax_err:  # noqa: BLE001
                            print(f"[Alpha-X 周期异常] {type(ax_err).__name__}: {ax_err}", flush=True)

                        if once:
                            return 0

                        for _sec_i in range(30):
                            time.sleep(1.0)
                            if (time.monotonic() - last_reload_check) >= 3.0:
                                last_reload_check = time.monotonic()
                                try:
                                    latest = load_runtime_config()
                                    latest_v = (latest.venue or "schwab").strip().lower()
                                    if latest_v not in VENUE_PRESETS:
                                        latest_v = "schwab"
                                    latest_is_cry = VENUE_PRESETS[latest_v]["market_track"] == "crypto_spot"
                                    latest_exec_m = str(latest.crypto_exec_mode or "spot").strip().lower() if latest_is_cry else "tradfi"
                                    if should_hot_reload_paper(
                                        mode=mode,
                                        fake_data=fake_data,
                                        once=once,
                                        pinned_venue=venue,
                                        pinned_strategy=strategy,
                                        custom_settings=settings,
                                        current_venue=eff_venue,
                                        current_strategy="prism_alpha_x",
                                        latest_venue=latest_v,
                                        latest_strategy="prism_alpha_x",
                                        current_crypto_exec_mode="usdm_futures",
                                        latest_crypto_exec_mode=latest_exec_m,
                                    ):
                                        print(
                                            f"[热切换] 检测到渠道/执行轨道变更 ({eff_venue}/usdm_futures -> {latest_v}/{latest_exec_m})，正在无缝重建模拟盘引擎…",
                                            flush=True,
                                        )
                                        c_journal.record("venue_reload", {"from_venue": eff_venue, "to_venue": latest_v, "to_mode": latest_exec_m})
                                        reload_requested = True
                                        break
                                except Exception:  # noqa: BLE001
                                    pass
                            if ws_feed is not None:
                                try:
                                    fast_res = step_ws_fast_positions(
                                        eff_venue,
                                        ws_feed,
                                        allow_live_execution=(mode == "live"),
                                    )
                                    if fast_res["events"]:
                                        print(f"[WS 1s 快通道触发] {fast_res['events']}", flush=True)
                                except Exception:  # noqa: BLE001
                                    pass
                        if reload_requested:
                            break
                except KeyboardInterrupt:
                    print("已手动停止。", flush=True)
                    return 0

            if reload_requested:
                hot_reloaded = True
                continue
            return 0

        eff_strategy = (
            (strategy or DEFAULT_STRATEGY_MODE)
            if mode == "live"
            else (strategy or rt_cfg.strategy_mode or DEFAULT_STRATEGY_MODE)
        )
        if not fake_data and is_crypto_track and eff_strategy not in {"core_index", "alpha_stock_swing"}:
            eff_strategy = "alpha_stock_swing"

        spec_check = STRATEGY_REGISTRY.get(eff_strategy)
        if mode == "live" and spec_check is not None and spec_check.paper_only and not bool(getattr(rt_cfg, "live_unlock_all_strategies", False)):
            _release_single_instance_lock(lock_fh)
            raise ValueError(f"策略 {eff_strategy} 默认处于模拟观察阶段；请先在设置 → 策略库中解锁「允许全部策略接入实盘」后再用于实盘")

        if settings is not None:
            cfg = (
                replace(settings, mode=mode, paper_calm_bull_margin_enabled=False, paper_max_gross_leverage=1.0)
                if mode != "paper"
                else settings
            )
        elif mode == "paper":
            paper_cap = float(rt_cfg.paper_capital_usd) if capital_usd is None else float(capital_usd)
            cfg = settings_for_strategy(eff_strategy, capital_usd=paper_cap, mode="paper")
        else:
            cfg = settings_for_strategy(eff_strategy, mode="live")

        if not fake_data and is_crypto_track and settings is None:
            crypto_uni = (
                tuple(x for x in ("BTCUSDT", "ETHUSDT") if x in rt_cfg.crypto_universe) or rt_cfg.crypto_universe[:2]
                if eff_strategy == "core_index"
                else rt_cfg.crypto_universe
            )
            cfg = apply_developer_overrides_to_settings(cfg, rt_cfg)
            cfg = replace(
                cfg,
                universe=crypto_uni,
                max_positions=max(cfg.max_positions, 2) if eff_strategy == "core_index" else cfg.max_positions,
                allow_extended_hours_orders=True,
                allow_fractional=True,
                qty_decimals=6,
                max_spread_bps=max(cfg.max_spread_bps, 60.0),
                paper_calm_bull_margin_enabled=False,
                paper_max_gross_leverage=1.0,
            )
        elif not fake_data and settings is None:
            cfg = apply_developer_overrides_to_settings(cfg, rt_cfg)

        reload_requested = False
        with contextlib.ExitStack() as stack:
            stack.callback(_release_single_instance_lock, lock_fh)
            if (
                mode == "paper"
                and not fake_data
                and not once
                and venue is None
                and settings is None
            ):
                _attach_parallel_sidecars(
                    stack,
                    current_venue=eff_venue,
                    is_crypto_track=is_crypto_track,
                    rt_cfg=rt_cfg,
                )

            if fake_data:
                if mode != "paper":
                    raise ValueError("只有 paper 模式允许 --fake-data 演练")
                from quant_system.llm.deepseek_client import DeepSeekClient

                fake_dir = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="aiq-fake-")))
                market = FakeMarketFeed(cfg.universe)
                broker = PaperBroker(
                    fake_dir / "ledger.json",
                    initial_capital=cfg.capital_usd,
                    max_gross_leverage=(
                        cfg.paper_max_gross_leverage if cfg.paper_calm_bull_margin_enabled else 1.0
                    ),
                    margin_rate_annual=cfg.paper_margin_rate_annual,
                )

                def _fake_http_post(_u, _h, body, _t):
                    text = body.decode("utf-8", errors="replace") if isinstance(body, (bytes, bytearray)) else json.dumps(body, ensure_ascii=False)
                    matched = [sym for sym in cfg.universe if f"'{sym}'" in text or f'"{sym}"' in text]
                    targets = matched or list(cfg.universe)
                    return {
                        "choices": [{
                            "message": {
                                "content": json.dumps({
                                    "assessments": {
                                        s: {"light": "green", "reason": "离线演练默认绿灯"}
                                        for s in targets
                                    }
                                })
                            }
                        }],
                        "usage": {"prompt_tokens": 100, "completion_tokens": 50},
                    }

                fake_llm_client = DeepSeekClient(
                    usage_path=fake_dir / "usage.json",
                    lock_path=fake_dir / "usage.lock",
                    key_provider=lambda: "offline-fake-key",
                    http_post=_fake_http_post,
                )
                risk_filter = LLMRiskFilter(
                    fake_llm_client,
                    headline_fetcher=lambda _sym: ([{"title": "Offline dry-run headline", "published_at": ""}], None),
                    settings=cfg,
                )
                runner_status_path = STATUS_PATH if STATUS_PATH != _DEFAULT_STATUS_PATH else (fake_dir / "status.json")
                runner_swing_path = fake_dir / "swing_state.json"
                runner_alpha_path = fake_dir / "alpha_state.json"
                runner_logs_dir = fake_dir / "logs"
                runner_kill_path = KILL_SWITCH_PATH if KILL_SWITCH_PATH != _DEFAULT_KILL_SWITCH_PATH else (fake_dir / "KILL_SWITCH")
            else:
                from quant_system.llm.provider_gateway import UnifiedLLMClient

                if eff_venue == "schwab":
                    from quant_system.broker.schwab_client import SchwabClient

                    client = SchwabClient()
                else:
                    from quant_system.venues.factory import create_venue_client

                    client = create_venue_client(eff_venue, rt_cfg)
                market = client
                llm_client = UnifiedLLMClient(rt_cfg, cap_usd=cfg.llm_cost_cap_usd)
                risk_filter = LLMRiskFilter(llm_client, settings=cfg, enabled=bool(rt_cfg.llm_enabled))
                eff_llm_sig: tuple[object, ...] = (
                    str(rt_cfg.llm_provider or "").strip().lower(),
                    str(rt_cfg.resolved_llm_model() or "").strip(),
                    str(rt_cfg.resolved_llm_base_url() or "").strip(),
                    bool(rt_cfg.llm_enabled),
                    round(float(rt_cfg.llm_cost_cap_usd), 4),
                    int(rt_cfg.llm_timeout_seconds),
                )
                eff_session_sig: tuple[object, ...] = (
                    str(getattr(rt_cfg, "us_session_mode", "23h") or "23h").strip().lower(),
                    round(float(cfg.extended_max_spread_bps), 2),
                    round(float(cfg.overnight_max_spread_bps), 2),
                    round(float(cfg.extended_position_scale), 3),
                    round(float(cfg.overnight_position_scale), 3),
                )
                if is_crypto_track:
                    c_root = PAPER_LEDGER_PATH.parents[1] / f"crypto_{eff_venue}"
                    eff_paper_ledger = c_root / "paper" / "ledger.json"
                    eff_live_ledger = c_root / "live" / "ledger.json"
                    runner_status_path = c_root / "status.json"
                    runner_swing_path = c_root / "swing_state.json"
                    runner_alpha_path = c_root / "alpha_state.json"
                    runner_logs_dir = c_root / "logs"
                else:
                    eff_paper_ledger = PAPER_LEDGER_PATH
                    eff_live_ledger = None
                    runner_status_path = STATUS_PATH
                    runner_swing_path = SWING_STATE_PATH
                    runner_alpha_path = ALPHA_STATE_PATH
                    runner_logs_dir = LOGS_DIR

                if mode == "paper":
                    broker = PaperBroker(
                        eff_paper_ledger,
                        initial_capital=cfg.capital_usd,
                        max_gross_leverage=(
                            cfg.paper_max_gross_leverage if cfg.paper_calm_bull_margin_enabled else 1.0
                        ),
                        margin_rate_annual=cfg.paper_margin_rate_annual,
                        fee_bps=10.0 if is_crypto_track else 0.0,
                        extended_extra_slip_bps=0.0 if is_crypto_track else cfg.extended_paper_extra_slip_bps,
                        overnight_extra_slip_bps=0.0 if is_crypto_track else cfg.overnight_paper_extra_slip_bps,
                    )
                else:
                    broker = LiveBroker(client, ledger_path=eff_live_ledger)
                runner_kill_path = KILL_SWITCH_PATH

            runner = TradingRunner(
                mode=mode,
                broker=broker,
                market_client=market,
                risk_filter=risk_filter,
                settings=cfg,
                journal=Journal(runner_logs_dir),
                status_path=runner_status_path,
                kill_switch_path=runner_kill_path,
                swing_state_path=runner_swing_path,
                alpha_state_path=runner_alpha_path,
                vol_monitor=LiveVolMonitor(allow_network=(not fake_data)),
                alpha_overrides=(rt_cfg.strategy_overrides if (mode == "paper" and not fake_data) else None),
                dry_run_orders=(bool(rt_cfg.dry_run_orders) if (mode == "paper" and not fake_data) else False),
            )
            if not fake_data:
                print(
                    format_startup_banner(
                        mode=mode,
                        venue=eff_venue,
                        market_track="crypto_spot" if is_crypto_track else "us_equity",
                        strategy_mode=cfg.strategy_mode,
                        capital_usd=cfg.capital_usd,
                        loop_seconds=cfg.loop_seconds,
                        llm_enabled=bool(rt_cfg.llm_enabled),
                        llm_provider=rt_cfg.llm_provider,
                        llm_model=rt_cfg.resolved_llm_model(),
                    ),
                    flush=True,
                )
            try:
                last_reload_check = time.monotonic()
                while True:
                    status = runner.run_cycle(force_active=fake_data)
                    print(format_status_line(status), flush=True)
                    if once:
                        return 0
                    sleep_total = max(1, int(cfg.loop_seconds))
                    for _sec_i in range(sleep_total):
                        time.sleep(1.0)
                        if (
                            mode == "paper"
                            and not fake_data
                            and settings is None
                            and (time.monotonic() - last_reload_check) >= 3.0
                        ):
                            last_reload_check = time.monotonic()
                            try:
                                latest = load_runtime_config()
                                latest_v = (latest.venue or "schwab").strip().lower()
                                if latest_v not in VENUE_PRESETS:
                                    latest_v = "schwab"
                                latest_is_cry = VENUE_PRESETS[latest_v]["market_track"] == "crypto_spot"
                                latest_exec_m = str(latest.crypto_exec_mode or "spot").strip().lower() if latest_is_cry else ""
                                latest_s = latest.strategy_mode or DEFAULT_STRATEGY_MODE
                                if latest_is_cry and latest_s not in {"core_index", "alpha_stock_swing"}:
                                    latest_s = "alpha_stock_swing"
                                latest_llm_sig: tuple[object, ...] = (
                                    str(latest.llm_provider or "").strip().lower(),
                                    str(latest.resolved_llm_model() or "").strip(),
                                    str(latest.resolved_llm_base_url() or "").strip(),
                                    bool(latest.llm_enabled),
                                    round(float(latest.llm_cost_cap_usd), 4),
                                    int(latest.llm_timeout_seconds),
                                )
                                latest_ro = latest.risk_overrides if isinstance(latest.risk_overrides, dict) else {}
                                latest_session_sig: tuple[object, ...] = (
                                    str(getattr(latest, "us_session_mode", "23h") or "23h").strip().lower(),
                                    round(float(latest_ro.get("extended_max_spread_bps", 35.0)), 2),
                                    round(float(latest_ro.get("overnight_max_spread_bps", 50.0)), 2),
                                    round(float(latest_ro.get("extended_position_scale", 0.75)), 3),
                                    round(float(latest_ro.get("overnight_position_scale", 0.50)), 3),
                                )
                                if should_hot_reload_paper(
                                    mode=mode,
                                    fake_data=fake_data,
                                    once=once,
                                    pinned_venue=venue,
                                    pinned_strategy=strategy,
                                    custom_settings=settings,
                                    current_venue=eff_venue,
                                    current_strategy=eff_strategy,
                                    latest_venue=latest_v,
                                    latest_strategy=latest_s,
                                    current_crypto_exec_mode=eff_crypto_exec_mode or "tradfi",
                                    latest_crypto_exec_mode=latest_exec_m or "tradfi",
                                    current_llm_sig=locals().get("eff_llm_sig", ()),
                                    latest_llm_sig=latest_llm_sig,
                                    current_session_sig=locals().get("eff_session_sig", ()),
                                    latest_session_sig=latest_session_sig,
                                ):
                                    print(
                                        f"[热切换] 检测到渠道/策略/AI模型变更 ({eff_venue}/{eff_strategy} -> {latest_v}/{latest_s}, LLM={latest_llm_sig[0]}/{latest_llm_sig[1]})，正在无缝重建模拟盘引擎…",
                                        flush=True,
                                    )
                                    runner.journal.record(
                                        "venue_reload",
                                        {
                                            "from_venue": eff_venue,
                                            "to_venue": latest_v,
                                            "from_strategy": eff_strategy,
                                            "to_strategy": latest_s,
                                        },
                                    )
                                    reload_requested = True
                                    break
                            except Exception:  # noqa: BLE001
                                pass
                    if reload_requested:
                        break
            except KeyboardInterrupt:
                print("已手动停止。", flush=True)
                return 0
            except Exception as error:  # noqa: BLE001
                runner.journal.record(
                    "crash",
                    {"mode": mode, "message": sanitize_text(f"{type(error).__name__}: {error}")},
                )
                print(f"程序异常退出：{type(error).__name__}，已写入崩溃日志。", flush=True)
                return 1

        if not reload_requested:
            return 0
        hot_reloaded = True
