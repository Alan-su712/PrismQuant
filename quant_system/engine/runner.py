"""主运行循环：60 秒一次行情采集、LLM 风险刷新、策略评估与风控下单。"""

from __future__ import annotations

import json
import math
import os
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

from quant_system.broker.base import BrokerError, Quote
from quant_system.broker.live_broker import LiveBroker
from quant_system.broker.paper_broker import PaperBroker
from quant_system.calendar import ET, is_regular_session
from quant_system.config import DEFAULT_STRATEGY_MODE, Settings, settings_for_strategy
from quant_system.data.bars import Bar, BarStore, filter_closed_daily_bars
from quant_system.engine.journal import Journal, sanitize_text
from quant_system.llm.risk_filter import LLMRiskFilter
from quant_system.paths import KILL_SWITCH_PATH, LOGS_DIR, PAPER_LEDGER_PATH, STATUS_PATH, SWING_STATE_PATH
from quant_system.risk.gate import Approved, OrderIntent, Rejected, RiskState, check_order
from quant_system.strategy.baa_canary import compute_baa_weights_from_bars
from quant_system.strategy.etf_dual_momentum import compute_target_weights_from_bars
from quant_system.strategy.us_industry_momentum import compute_industry_weights_from_bars
from quant_system.strategy.us_vol_managed_core import compute_vol_core_weights_from_bars
from quant_system.strategy.intraday_trend import IntradayTrendStrategy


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
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix="stat-",
            suffix=".tmp",
            delete=False,
        ) as fh:
            tmp = Path(fh.name)
            fh.write(json.dumps(payload, ensure_ascii=False, indent=2))
        os.replace(tmp, path)
    except OSError:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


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
    ) -> None:
        if mode not in {"paper", "live"}:
            raise ValueError(f"未知模式：{mode}")
        self.mode = mode
        self.broker = broker
        self.market = market_client
        self.strategy = strategy or IntradayTrendStrategy()
        self.settings = settings or Settings()
        self.risk_filter = risk_filter or LLMRiskFilter(settings=self.settings)
        self.journal = journal or Journal(LOGS_DIR)
        self.status_path = Path(status_path or STATUS_PATH)
        self.kill_switch_path = Path(kill_switch_path or KILL_SWITCH_PATH)
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self.bar_store = BarStore(maxlen=400)
        self.consecutive_errors = 0
        self.safe_paused = False
        self._last_heartbeat_at: datetime | None = None
        self._last_signals: dict[str, dict] = {}
        self.swing_state_path = Path(swing_state_path or SWING_STATE_PATH)
        self._daily_bars_cache: dict[tuple[str, str], list[Bar]] = {}
        self._target_cache: dict[str, dict[str, float]] = {}
        self._cache_day: str | None = None

    def run_cycle(self, *, force_active: bool = False) -> dict:
        now = self._clock()
        kill_active = is_kill_switch_active(self.kill_switch_path)
        regular_open = is_regular_session(now) or force_active

        if not regular_open:
            # 非交易时段仅每 5 分钟记录一次心跳，不拉取分钟 K 线或提交订单
            should_hb = (
                self._last_heartbeat_at is None
                or (now - self._last_heartbeat_at) >= timedelta(minutes=5)
            )
            if should_hb:
                self._last_heartbeat_at = now
                self.journal.record(
                    "heartbeat",
                    {"mode": self.mode, "session": "closed", "kill_switch": kill_active},
                    now=now,
                )
            status = self._write_status(now, {}, kill_active, session_open=False)
            return status

        quotes: dict[str, Quote] = {}
        try:
            quotes = self.market.quotes(self.settings.universe)
            prev_fill_count = len(self.broker.fills()) if hasattr(self.broker, "fills") else 0
            self.broker.sync(quotes if self.mode == "paper" else None)
            if hasattr(self.broker, "fills"):
                for fill in self.broker.fills()[prev_fill_count:]:
                    self.journal.record("fill", fill, now=now)

            intraday = self.settings.strategy_mode == "intraday"
            for sym in (self.settings.universe if intraday else ()):
                have = len(self.bar_store.closed_bars(sym, now))
                # 冷启动（热身柱不足 60 根）回看 5 天以跨过周末/节假日；热身后只增量回看 15 分钟
                bar_start = now - (timedelta(days=5) if have < 60 else timedelta(minutes=15))
                bars = self.market.minute_bars(sym, bar_start, now)
                if bars:
                    self.bar_store.update(sym, bars, now)

            if self.risk_filter.needs_refresh(now):
                refreshed = self.risk_filter.refresh(self.settings.universe, now)
                self.journal.record(
                    "llm",
                    {
                        "mode": self.mode,
                        "fresh": self.risk_filter.is_fresh(now),
                        "error": self.risk_filter._last_error,
                        "counts": {
                            light: sum(1 for a in refreshed.values() if a.light == light)
                            for light in ("green", "yellow", "red")
                        },
                    },
                    now=now,
                )

            positions = self.broker.positions()
            open_orders = self.broker.open_orders()
            cash = self.broker.available_cash() if hasattr(self.broker, "available_cash") else self.broker.cash()
            orders_today = self.broker.orders_today() if hasattr(self.broker, "orders_today") else 0
            daily_pnl = self.broker.daily_pnl() if hasattr(self.broker, "daily_pnl") else 0.0
            stopped_out = self.broker.stopped_out_symbols() if hasattr(self.broker, "stopped_out_symbols") else set()

            llm_fresh = self.risk_filter.is_fresh(now)
            llm_lights = {sym: self.risk_filter.light_for(sym, now) for sym in self.settings.universe}
            risk_state = RiskState(
                now=now,
                kill_switch_active=kill_active,
                cash=cash,
                positions=positions,
                open_orders=open_orders,
                orders_today=orders_today,
                daily_pnl=daily_pnl,
                llm_fresh=llm_fresh,
                llm_lights=llm_lights,
            )

            exit_intents: list[tuple[OrderIntent, bool]] = []
            entry_intents: list[tuple[float, OrderIntent]] = []
            self._last_signals = {}

            if not intraday:
                exit_intents, entry_intents, self._last_signals = self._swing_intents(
                    now, quotes, positions, open_orders, cash, stopped_out, llm_lights, llm_fresh
                )

            for sym in (self.settings.universe if intraday else ()):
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

            # 出场优先执行
            for intent, was_stopped in exit_intents:
                self._execute_intent(intent, risk_state, now, stopped_out=was_stopped)
                risk_state = self._refresh_risk_state(now, kill_active, llm_fresh, llm_lights)

            # 再执行入场：信号强度高者优先，并按最新可用现金钳制金额，避免后序标的被误拒
            if not self.safe_paused:
                entry_intents.sort(key=lambda item: (-item[0], item[1].symbol))
                for _strength, intent in entry_intents:
                    clamped = min(intent.desired_notional, risk_state.cash)
                    if clamped < intent.desired_notional:
                        intent = OrderIntent(
                            symbol=intent.symbol,
                            side=intent.side,
                            quote=intent.quote,
                            desired_notional=math.floor(clamped * 100 + 1e-9) / 100,
                            desired_quantity=intent.desired_quantity,
                            reason=intent.reason,
                        )
                    self._execute_intent(intent, risk_state, now, stopped_out=False)
                    risk_state = self._refresh_risk_state(now, kill_active, llm_fresh, llm_lights)

            self.consecutive_errors = 0
            self.safe_paused = False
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
        except Exception as error:
            self.consecutive_errors += 1
            if self.consecutive_errors >= 5:
                self.safe_paused = True
            self.journal.record(
                "error",
                {
                    "mode": self.mode,
                    "consecutive_errors": self.consecutive_errors,
                    "safe_paused": self.safe_paused,
                    "message": sanitize_text(f"{type(error).__name__}: {error}"),
                },
                now=now,
            )

        return self._write_status(now, quotes, kill_active, session_open=True)

    def _read_swing_state(self) -> dict:
        try:
            data = json.loads(self.swing_state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _swing_targets(self, now: datetime, today_et: str, held: dict) -> dict[str, float]:
        """今日目标权重；日线每个标的每个美东日最多拉取一次。"""
        s = self.settings
        if s.strategy_mode == "core_index":
            n = len(s.universe)
            return {sym: 1.0 / n for sym in s.universe}
        if self._cache_day != today_et:
            self._daily_bars_cache.clear()
            self._target_cache.clear()
            self._cache_day = today_et
        if today_et in self._target_cache:
            return self._target_cache[today_et]
        bars_by_symbol: dict[str, list[Bar]] = {}
        for sym in s.universe:
            key = (sym, today_et)
            if key not in self._daily_bars_cache:
                raw = self.market.daily_bars(sym, now - timedelta(days=430), now)
                self._daily_bars_cache[key] = filter_closed_daily_bars(raw, now)
            bars_by_symbol[sym] = self._daily_bars_cache[key]
        if s.strategy_mode == "baa_canary":
            weights, _state, _canary = compute_baa_weights_from_bars(bars_by_symbol)
            if _state == "insufficient":
                weights = {}
            elif not weights:
                weights = {s.defensive_symbol: 1.0}  # 金丝雀转负且配置为现金防御：持有短债作为现金
        elif s.strategy_mode == "us_vol_managed_core":
            weights, _info = compute_vol_core_weights_from_bars(bars_by_symbol)
        elif s.strategy_mode == "us_industry_momentum":
            weights, _ranked = compute_industry_weights_from_bars(bars_by_symbol, list(held))
        else:
            weights, _ranked = compute_target_weights_from_bars(bars_by_symbol, list(held))
        self._target_cache[today_et] = weights
        return weights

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
        """双速引擎：快层每 60 秒盯盘止损；慢层按月用已收盘日线调仓，持仓过夜不平仓。"""
        s = self.settings
        exits: list[tuple[OrderIntent, bool]] = []
        entries: list[tuple[float, OrderIntent]] = []
        signals: dict[str, dict] = {}
        et_now = now.astimezone(ET)
        today_et = et_now.strftime("%Y-%m-%d")
        current_ym = et_now.strftime("%Y-%m")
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
                self.journal.record("signal", {"symbol": sym, "action": "SELL", "reason": reason}, now=now)

        # 慢层：每个美东月只调仓一次，调仓完成前每个周期继续推进
        if self._read_swing_state().get("last_rebalance_ym") == current_ym:
            return exits, entries, signals
        target = self._swing_targets(now, today_et, held)
        if not target:
            signals["_swing"] = {"action": "HOLD", "reason": "日线数据不足，本次不调仓"}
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
        pending_exit = bool(non_target) or bool(open_sell) or bool(stop_syms)
        if pending_exit:
            return exits, entries, signals

        def blocked(sym: str) -> bool:
            if sym in stopped_out:
                return True
            return s.llm_required and (not llm_fresh or llm_lights.get(sym) == "red")

        equity = cash + sum(
            p.quantity * (quotes[sym].mid if sym in quotes and quotes[sym].mid > 0 else p.avg_price)
            for sym, p in held.items()
        )
        settled = True
        for sym, weight in sorted(target.items(), key=lambda kv: (-kv[1], kv[0])):
            if sym in held:
                continue
            if sym in open_buy or blocked(sym):
                settled = False  # 买单还没成交，或被红灯/AI 过期/当日止损暂时拦住：本月调仓不算完成
                continue
            light = llm_lights.get(sym, "missing")
            full_cap = s.strategy_mode == "etf_dual_momentum" and sym == s.defensive_symbol
            cap = s.capital_usd * (1.0 if full_cap else s.max_position_pct) * (0.5 if light == "yellow" else 1.0)
            desired = min(equity * weight, cap, s.max_order_notional_usd, cash)
            desired = math.floor(desired * 100 + 1e-9) / 100
            if desired < s.min_order_notional_usd:
                continue  # 金额过小无法下单，视为本月已处理
            settled = False
            entries.append((
                weight,
                OrderIntent(
                    symbol=sym, side="BUY", quote=quotes.get(sym), desired_notional=desired,
                    reason=f"月度调仓建仓 目标权重 {weight:.0%}",
                ),
            ))
            signals[sym] = {"action": "BUY", "reason": f"月度调仓建仓 目标权重 {weight:.0%}", "strength": weight}
        if settled:
            _atomic_write_json(
                self.swing_state_path, {"last_rebalance_ym": current_ym, "updated_at": now.isoformat()}
            )
            self.journal.record("rebalance", {"month": current_ym, "target": target}, now=now)
        return exits, entries, signals

    def _refresh_risk_state(
        self,
        now: datetime,
        kill_active: bool,
        llm_fresh: bool,
        llm_lights: dict[str, str],
    ) -> RiskState:
        cash = self.broker.available_cash() if hasattr(self.broker, "available_cash") else self.broker.cash()
        orders_today = self.broker.orders_today() if hasattr(self.broker, "orders_today") else 0
        daily_pnl = self.broker.daily_pnl() if hasattr(self.broker, "daily_pnl") else 0.0
        return RiskState(
            now=now,
            kill_switch_active=kill_active,
            cash=cash,
            positions=self.broker.positions(),
            open_orders=self.broker.open_orders(),
            orders_today=orders_today,
            daily_pnl=daily_pnl,
            llm_fresh=llm_fresh,
            llm_lights=llm_lights,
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
            self.journal.record(
                "risk_reject",
                {"symbol": decision.symbol, "side": decision.side, "reason": decision.reason},
                now=now,
            )
            return
        assert isinstance(decision, Approved)
        order_id = self.broker.submit_limit(
            decision.symbol,
            decision.side,
            decision.quantity,
            decision.limit_price,
        )
        if stopped_out and hasattr(self.broker, "mark_stopped_out"):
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

    def _write_status(
        self,
        now: datetime,
        quotes: dict[str, Quote],
        kill_active: bool,
        *,
        session_open: bool,
    ) -> dict:
        positions = self.broker.positions()
        equity = self.broker.cash()
        for sym, pos in positions.items():
            q = quotes.get(sym)
            px = q.mid if (q and q.mid > 0) else (pos.avg_price or 0.0)
            equity += pos.quantity * px
        payload = {
            "mode": self.mode,
            "strategy_mode": self.settings.strategy_mode,
            "updated_at": now.isoformat(),
            "updated_et": now.astimezone(ET).strftime("%Y-%m-%d %H:%M:%S ET"),
            "session_open": session_open,
            "kill_switch": kill_active,
            "safe_paused": self.safe_paused,
            "consecutive_errors": self.consecutive_errors,
            "cash": round(self.broker.cash(), 4),
            "equity": round(equity, 4),
            "daily_pnl": round(self.broker.daily_pnl(), 4) if hasattr(self.broker, "daily_pnl") else 0.0,
            "positions": {
                sym: {
                    "quantity": pos.quantity,
                    "avg_price": pos.avg_price,
                    "market_value": round(pos.quantity * (quotes[sym].mid if sym in quotes and quotes[sym].mid > 0 else pos.avg_price), 4),
                }
                for sym, pos in positions.items()
            },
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
        }
        _atomic_write_json(self.status_path, payload)
        return payload


def format_status_line(status: dict) -> str:
    """每个周期一行中文摘要，方便不看代码的人确认系统在正常工作。"""
    mode = "实盘" if status.get("mode") == "live" else "模拟盘"
    sess = "交易中" if status.get("session_open") else "休市"
    kill = "｜⚠紧急停止已开启" if status.get("kill_switch") else ""
    err = f"｜连续异常{status.get('consecutive_errors')}次" if status.get("consecutive_errors") else ""
    paused = "｜已安全暂停" if status.get("safe_paused") else ""
    return (
        f"[{status.get('updated_et', '')}] {mode}/{status.get('strategy_mode', '')} {sess}"
        f"｜权益 ${float(status.get('equity', 0.0)):.2f}｜现金 ${float(status.get('cash', 0.0)):.2f}"
        f"｜持仓 {len(status.get('positions') or {})} 只｜挂单 {len(status.get('open_orders') or [])} 笔"
        f"{kill}{err}{paused}"
    )


def run(
    mode: str = "paper",
    *,
    once: bool = False,
    fake_data: bool = False,
    strategy: str | None = None,
    settings: Settings | None = None,
) -> int:
    cfg = settings or settings_for_strategy(strategy or DEFAULT_STRATEGY_MODE)
    if mode not in {"paper", "live"}:
        raise ValueError(f"不支持的运行模式：{mode}")

    if fake_data:
        if mode != "paper":
            raise ValueError("只有 paper 模式允许 --fake-data 演练")
        import tempfile as _tempfile
        from quant_system.llm.deepseek_client import DeepSeekClient

        market = FakeMarketFeed(cfg.universe)
        broker = PaperBroker(PAPER_LEDGER_PATH, initial_capital=cfg.capital_usd)
        fake_dir = Path(_tempfile.mkdtemp(prefix="aiq-fake-"))
        fake_llm_client = DeepSeekClient(
            usage_path=fake_dir / "usage.json",
            lock_path=fake_dir / "usage.lock",
            key_provider=lambda: "offline-fake-key",
            http_post=lambda _u, _h, _b, _t: {
                "choices": [{
                    "message": {
                        "content": json.dumps({
                            "assessments": {
                                s: {"light": "green", "reason": "离线演练默认绿灯"}
                                for s in cfg.universe
                            }
                        })
                    }
                }],
                "usage": {"prompt_tokens": 100, "completion_tokens": 50},
            },
        )
        risk_filter = LLMRiskFilter(
            fake_llm_client,
            headline_fetcher=lambda _sym: ([{"title": "Offline dry-run headline", "published_at": ""}], None),
            settings=cfg,
        )
    else:
        from quant_system.broker.schwab_client import SchwabClient

        client = SchwabClient()
        market = client
        risk_filter = LLMRiskFilter(settings=cfg)
        if mode == "paper":
            broker = PaperBroker(PAPER_LEDGER_PATH, initial_capital=cfg.capital_usd)
        else:
            broker = LiveBroker(client)

    runner = TradingRunner(
        mode=mode,
        broker=broker,
        market_client=market,
        risk_filter=risk_filter,
        settings=cfg,
    )
    try:
        while True:
            status = runner.run_cycle(force_active=fake_data)
            print(format_status_line(status), flush=True)
            if once:
                return 0
            for _ in range(max(1, int(cfg.loop_seconds))):
                time.sleep(1.0)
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
