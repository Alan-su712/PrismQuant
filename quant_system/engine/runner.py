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
from quant_system.config import Settings
from quant_system.data.bars import Bar, BarStore
from quant_system.engine.journal import Journal, sanitize_text
from quant_system.llm.risk_filter import LLMRiskFilter
from quant_system.paths import KILL_SWITCH_PATH, LOGS_DIR, PAPER_LEDGER_PATH, STATUS_PATH
from quant_system.risk.gate import Approved, OrderIntent, Rejected, RiskState, check_order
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

            for sym in self.settings.universe:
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

            for sym in self.settings.universe:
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


def run(
    mode: str = "paper",
    *,
    once: bool = False,
    fake_data: bool = False,
    settings: Settings | None = None,
) -> int:
    cfg = settings or Settings()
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
            runner.run_cycle(force_active=fake_data)
            if once:
                return 0
            time.sleep(cfg.loop_seconds)
    except KeyboardInterrupt:
        return 0
