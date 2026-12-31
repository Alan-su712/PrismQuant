"""主运行循环：60 秒一次行情采集、止损优先保护、LLM 风险刷新、策略评估与风控下单。"""

from __future__ import annotations

import contextlib
import hashlib
import inspect
import json
import logging
import math
import tempfile
import threading
import time
from contextvars import ContextVar
from copy import copy
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Sequence
from urllib.parse import urlsplit

if TYPE_CHECKING:
    from quant_system.runtime_config import UserRuntimeConfig

from quant_system.broker.base import BrokerError, Quote
from quant_system.broker.live_broker import LiveBroker
from quant_system.broker.paper_broker import PaperBroker, visible_quotes
from quant_system.engine.paper_validation import paper_scope, verified_paper_report
from quant_system.calendar import (
    ET,
    is_crypto_symbol,
    is_us_session_open,
    normalize_us_session_mode,
    us_session_phase,
)
from quant_system.config import (
    DEFAULT_STRATEGY_MODE,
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
from quant_system.io_utils import atomic_write_json, ensure_utc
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
from quant_system.secrets_store import default_secrets_path, get_vault_for_secrets_path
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

from quant_system.engine.runner_support import (
    FakeMarketFeed as FakeMarketFeed,
    _acquire_single_instance_lock as _acquire_single_instance_lock,
    _atomic_write_json as _atomic_write_json,
    _release_single_instance_lock as _release_single_instance_lock,
    _resolve_sidecar_crypto_targets as _resolve_sidecar_crypto_targets,
    _resolve_sidecar_crypto_venue as _resolve_sidecar_crypto_venue,
    _resolve_sidecar_tradfi_venue as _resolve_sidecar_tradfi_venue,
    _should_skip_crypto_sidecars as _should_skip_crypto_sidecars,
    _start_crypto_alpha_x_sidecar as _start_crypto_alpha_x_sidecar,
    _start_crypto_spot_sidecar as _start_crypto_spot_sidecar,
    _start_tradfi_paper_sidecar as _start_tradfi_paper_sidecar,
    format_startup_banner as format_startup_banner,
    format_status_line as format_status_line,
    resolve_runner_lock_path as resolve_runner_lock_path,
    should_hot_reload_paper as should_hot_reload_paper,
)


def is_kill_switch_active(path: Path | None = None) -> bool:
    return Path(path or KILL_SWITCH_PATH).exists()


def _live_entry_allowed(kill_path: Path, config_path: Path | None = None) -> bool:
    """仅用于新增风险的委托；保护性减仓和撤单保留原路径。"""
    from quant_system.dashboard.routes_trading_settings import _check_left_track_freeze_guard
    from quant_system.runtime_config import DEFAULT_RUNTIME_CONFIG_PATH

    allowed, _ = _check_left_track_freeze_guard(
        {"execution_mode": "live"}, config_path=config_path or DEFAULT_RUNTIME_CONFIG_PATH,
    )
    return allowed and not is_kill_switch_active(kill_path)


def _execution_stamp(config_path: Path | None = None) -> tuple[int, int, int] | None:
    """设置写入采用原子替换。读不到版本时不能确认授权仍在。"""
    from quant_system.runtime_config import DEFAULT_RUNTIME_CONFIG_PATH

    try:
        meta = Path(config_path or DEFAULT_RUNTIME_CONFIG_PATH).stat()
        return meta.st_ino, meta.st_mtime_ns, meta.st_size
    except OSError:
        return None


def _vault_current(vault) -> bool:
    if hasattr(vault, "unsealed_now"):
        return vault.unsealed_now() is True
    state = vault.status()
    return (state.get("enrolled") is True and state.get("sealed") is False
            and not state.get("emergency_locked") and state.get("unsealed", True) is True)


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


def _callable_accepts_kwarg(fn: Any, name: str) -> bool:
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    for p in sig.parameters.values():
        if p.name == name or p.kind == inspect.Parameter.VAR_KEYWORD:
            return True
    return False


def _local_ollama(cfg: UserRuntimeConfig) -> bool:
    if cfg.llm_provider != "ollama":
        return False
    try:
        endpoint = urlsplit(cfg.resolved_llm_base_url())
        return (endpoint.scheme in {"http", "https"} and endpoint.username is None
                and endpoint.hostname in {"localhost", "127.0.0.1", "::1"} and endpoint.port != 0)
    except ValueError:
        return False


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
        self._local_paper_lights = False
        self._paper_lights_ready = None
        self._paper_lights_received = None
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
        # FIX-4: 线程安全 broker 锁与独立于 run_cycle 返回的秒级急停监控线程
        self._broker_lock = threading.RLock()
        self._kill_monitor_lock = threading.RLock()
        self._kill_state_lock = threading.RLock()
        self._kill_monitor_stop = threading.Event()
        self._kill_monitor_thread: threading.Thread | None = None
        self._kill_cancel_verified = False
        self._kill_cancelled_order_ids: set[str] = set()
        self._last_kill_venue_order_ids: set[str] | None = None

    def _paper_evidence(self) -> dict[str, str]:
        if self.mode != "paper" or self.dry_run_orders or not isinstance(self.broker, PaperBroker):
            return {}
        scope = self.broker.paper_scope()
        if (scope.get("strategy_mode") != self.settings.strategy_mode
                or scope.get("venue") != getattr(self.market, "venue_id", None)):
            return {}
        return scope

    def _monthly_paper(self) -> bool:
        return self.mode == "paper" and self.settings.strategy_mode in ("pure_math_cta", "allweather_hrp_dual_mom")

    def _lights_visible(self, now: datetime) -> bool:
        return self._paper_lights_received is None or self._paper_lights_received <= now

    def _fetch_quotes(self, symbols: list[str]) -> tuple[datetime, dict[str, Quote]]:
        from quant_system.broker.schwab_client import SchwabClient

        if self.mode == "live" and isinstance(self.market, SchwabClient):
            raw = self.market.quotes(symbols, require_realtime=True)
        else:
            raw = self.market.quotes(symbols)
        now = self._clock()
        quotes = visible_quotes(raw or {}, now)
        if self._monthly_paper():
            # 在缓存、止损和估值之前做同一次检查，避免无效价格只在撮合时被拒绝。
            quotes = {s: q for s, q in quotes.items() if 0 < q.bid <= q.ask and math.isfinite(q.ask)
                      and (ensure_utc(now) - ensure_utc(q.timestamp)).total_seconds() <= self.settings.max_quote_age_s}
        self._last_quotes = visible_quotes(self._last_quotes, now)
        self._cache_quotes(quotes)
        return now, quotes

    def _cache_quotes(self, quotes: dict[str, Quote]) -> None:
        for sym, q in (quotes or {}).items():
            if q is not None and math.isfinite(q.mid) and q.mid > 0:
                self._last_quotes[sym] = q

    def _reconcile_stale_open_orders(self, now: datetime, quotes: dict[str, Quote]) -> None:
        """清理跳空踏空的滞留限价卖单与超时冻结资金的未成交买单。"""
        stale_buy_max_age_s = max(180.0, float(self.settings.loop_seconds) * 3.0)
        now_utc = ensure_utc(now)
        quotes = visible_quotes(quotes, now)
        with (self._broker_lock if self.mode == "paper" else contextlib.nullcontext()):
            open_list = list(self.broker.open_orders())
        for order in open_list:
            if ensure_utc(order.created_at) > now_utc:
                continue
            if str(getattr(order, "order_id", "")).startswith("INTENT:"):
                continue
            o_side = str(order.side).upper()
            q = quotes.get(order.symbol)
            if self._monthly_paper() and q and ensure_utc(q.timestamp) <= ensure_utc(order.created_at):
                q = None
            if o_side == "SELL" and q is not None and q.bid > 0 and order.limit_price > q.bid * 1.003:
                try:
                    with (self._broker_lock if self.mode == "paper" else contextlib.nullcontext()):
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
                        with (self._broker_lock if self.mode == "paper" else contextlib.nullcontext()):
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

    def _get_kill_state_lock(self) -> threading.RLock:
        lock = getattr(self, "_kill_state_lock", None)
        if lock is None:
            lock = threading.RLock()
            self._kill_state_lock = lock
        return lock

    def _fetch_real_open_orders_for_kill(self) -> tuple[bool, list[Any]]:
        """急停核对用实时开放挂单 + 本地未决挂单/意图占位；本地未知 BUY 绝不能被当成“已清空”。"""
        state_lock = self._get_kill_state_lock()
        refresh_fn = getattr(self.broker, "refresh_open_orders", None)
        if callable(refresh_fn):
            try:
                raw_orders = list(refresh_fn() or [])
                with state_lock:
                    self._last_kill_venue_order_ids = {str(getattr(o, "order_id", "")) for o in raw_orders}
                # LiveBroker.open_orders 会在刷新后的真实挂单上合并尚未确认终态的 pending_orders
                # 与 pending_intents 占位（INTENT:<cid>）；急停核对必须看到这些本地记录，
                # 否则接口短暂漏单会把仍可能成交的 BUY 误判为已撤销。
                views = list(self.broker.open_orders() or [])
                seen: set[str] = set()
                combined: list[Any] = []
                for order in [*raw_orders, *views]:
                    oid = str(getattr(order, "order_id", ""))
                    if oid in seen:
                        continue
                    seen.add(oid)
                    combined.append(order)
                return True, combined
            except Exception as err:  # noqa: BLE001
                with state_lock:
                    self._last_kill_venue_order_ids = None
                logger.warning("KILL Switch 刷新真实开放挂单失败：%s", err)
                return False, []
        with state_lock:
            self._last_kill_venue_order_ids = None
        try:
            with (self._broker_lock if self.mode == "paper" else contextlib.nullcontext()):
                raw_orders = list(self.broker.open_orders() or [])
            return True, raw_orders
        except Exception as err:  # noqa: BLE001
            logger.warning("KILL Switch 读取开放挂单失败：%s", err)
            return False, []

    def cancel_open_buy_orders_on_kill(
        self,
        now: datetime | None = None,
        *,
        max_attempts: int = 3,
    ) -> int:
        """KILL Switch 激活时刷新真实挂单并立即撤销全部未成交 BUY（绝不撤保护性 SELL），撤后核对且失败自动重试。"""
        eff_now = now or self._clock()
        cancelled_ids: set[str] = set()
        state_lock = self._get_kill_state_lock()
        with state_lock:
            session_cancelled = getattr(self, "_kill_cancelled_order_ids", None)
            if not isinstance(session_cancelled, set):
                session_cancelled = set()
                self._kill_cancelled_order_ids = session_cancelled

        def _is_settled_local_only(oid: str) -> bool:
            with state_lock:
                if oid not in session_cancelled:
                    return False
                venue_ids = getattr(self, "_last_kill_venue_order_ids", None)
                return venue_ids is not None and oid not in venue_ids

        verified_clean = False
        attempts = max(1, int(max_attempts))
        # 不持有 broker 全局锁跨越刷新、撤单、重试与复查的网络调用：保护性 SELL 仍需同一通道，
        # 若这里持锁数秒，止损/止盈会排队甚至被 KILL 撤单饿死。撤单/递单竞争由持续急停扫描收敛。
        for _attempt in range(attempts):
            ok_fetch, real_orders = self._fetch_real_open_orders_for_kill()
            if not ok_fetch:
                verified_clean = False
                continue
            buy_orders = [o for o in real_orders if str(getattr(o, "side", "")).upper() == "BUY"]
            actionable = [
                o
                for o in buy_orders
                if not str(getattr(o, "order_id", "")).startswith("INTENT:")
                and not _is_settled_local_only(str(getattr(o, "order_id", "")))
            ]
            unresolved_intent_buys = [o for o in buy_orders if str(getattr(o, "order_id", "")).startswith("INTENT:")]
            if not actionable:
                # 本地未决意图可能已送达交易所且只短暂漏出挂单列表；没有真实单号可撤时
                # 绝不能把“当前列表未见 BUY”判为已清空，保持未确认并让监控继续复查。
                verified_clean = not unresolved_intent_buys
                break

            had_cancel_err = False
            for order in actionable:
                oid_str = str(getattr(order, "order_id", ""))
                try:
                    with (self._broker_lock if self.mode == "paper" else contextlib.nullcontext()):
                        self.broker.cancel(order.order_id)
                    with state_lock:
                        session_cancelled.add(oid_str)
                    if oid_str not in cancelled_ids:
                        cancelled_ids.add(oid_str)
                        self.journal.record(
                            "order_cancel",
                            {
                                "mode": self.mode,
                                "order_id": order.order_id,
                                "symbol": order.symbol,
                                "side": "BUY",
                                "limit_price": order.limit_price,
                                "reason": "kill_switch_activated",
                            },
                            now=eff_now,
                        )
                except Exception as cancel_err:  # noqa: BLE001
                    had_cancel_err = True
                    logger.warning("KILL Switch 撤销买单 %s 失败（将重试）：%s", order.order_id, cancel_err)

            # 撤单后立即重新刷新并合并本地 pending_orders/INTENT 占位核对 BUY 是否清空。
            ok_verify, verify_orders = self._fetch_real_open_orders_for_kill()
            if not ok_verify:
                verified_clean = False
                continue
            remaining_buys = [o for o in verify_orders if str(getattr(o, "side", "")).upper() == "BUY"]
            remaining_real = [
                o
                for o in remaining_buys
                if not str(getattr(o, "order_id", "")).startswith("INTENT:")
                and not _is_settled_local_only(str(getattr(o, "order_id", "")))
            ]
            remaining_unresolved = [o for o in remaining_buys if str(getattr(o, "order_id", "")).startswith("INTENT:")]
            if not remaining_real and not remaining_unresolved and not had_cancel_err:
                verified_clean = True
                break
            verified_clean = False
            if remaining_unresolved and not remaining_real and not had_cancel_err:
                # 等待下一轮监控重新查单，而不是在同一轮空转或误判清空。
                break

        with state_lock:
            self._kill_cancel_verified = verified_clean
        return len(cancelled_ids)

    def _kill_monitor_loop(self, poll_interval_s: float) -> None:
        base_interval = max(0.05, min(0.5, float(poll_interval_s)))
        verified_backoff = max(2.0, base_interval * 10.0)
        wait_s = base_interval
        state_lock = self._get_kill_state_lock()
        while not self._kill_monitor_stop.wait(wait_s):
            try:
                if not is_kill_switch_active(self.kill_switch_path):
                    with state_lock:
                        self._kill_cancel_verified = False
                        session_cancelled = getattr(self, "_kill_cancelled_order_ids", None)
                        if isinstance(session_cancelled, set):
                            session_cancelled.clear()
                    wait_s = base_interval
                    continue
                # KILL 持续激活时定期复查防迟到在途挂单；一旦核对清空后退避至 2.0s，
                # 绝不覆盖 _kill_cancel_verified 或以 0.15s 频率轰炸券商限流。
                self.cancel_open_buy_orders_on_kill(max_attempts=2)
                with state_lock:
                    is_verified = bool(self._kill_cancel_verified)
                wait_s = verified_backoff if is_verified else base_interval
            except Exception as err:  # noqa: BLE001
                with state_lock:
                    self._kill_cancel_verified = False
                wait_s = base_interval
                logger.warning("KILL Switch 独立监控线程异常（将继续重试）：%s", err)

    def start_kill_switch_monitor(self, *, poll_interval_s: float = 0.15) -> bool:
        """启动独立于 run_cycle 返回的亚秒级急停监控线程，确保 KILL 创建后 <=1s 内刷新并撤开仓 BUY。"""
        with self._kill_monitor_lock:
            if self._kill_monitor_thread is not None and self._kill_monitor_thread.is_alive():
                return False
            self._kill_monitor_stop.clear()
            with self._get_kill_state_lock():
                self._kill_cancel_verified = False
                self._kill_cancelled_order_ids.clear()
                self._last_kill_venue_order_ids = None
            t = threading.Thread(
                target=self._kill_monitor_loop,
                args=(poll_interval_s,),
                name="pq-kill-switch-monitor",
                daemon=True,
            )
            self._kill_monitor_thread = t
            t.start()
            return True

    def stop_kill_switch_monitor(self) -> None:
        with self._kill_monitor_lock:
            t = self._kill_monitor_thread
            self._kill_monitor_stop.set()
            self._kill_monitor_thread = None
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=1.5)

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
                    submitted = self._execute_intent(urgent_intent, pre_state, now, stopped_out=True)
                    if submitted:
                        urgent_signals[sym] = {"action": "SELL", "reason": reason}
                    else:
                        rej_reason = str((self._last_risk_reject or {}).get("reason") or "紧急硬止损卖出被拒绝")
                        urgent_signals[sym] = {"action": "SELL", "reason": reason, "error": rej_reason}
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
        started_local_monitor = self.start_kill_switch_monitor()
        try:
            return self._run_cycle_inner(force_active=force_active)
        finally:
            if started_local_monitor:
                self.stop_kill_switch_monitor()

    def _run_cycle_inner(self, *, force_active: bool = False) -> dict:
        now = self._clock()
        kill_active = is_kill_switch_active(self.kill_switch_path)
        suspended = self.safe_paused or kill_active or force_active
        if kill_active:
            try:
                self.cancel_open_buy_orders_on_kill(now)
            except Exception as err:  # noqa: BLE001
                logger.warning("KILL Switch 初检撤买单异常：%s", err)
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
                        **({} if suspended else self._paper_evidence()),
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
            now, quotes = self._fetch_quotes(quote_syms)

            sync_error_msg = ""
            paper_swing = self._monthly_paper() and isinstance(self.broker, PaperBroker)
            with (self._broker_lock if self.mode == "paper" else contextlib.nullcontext()):
                prev_fill_count = len(self.broker.fills()) if hasattr(self.broker, "fills") else 0
                try:
                    if paper_swing:
                        # 超时撤单要先于模拟撮合，避免第一笔迟到行情使过期买单成交。
                        self._reconcile_stale_open_orders(now, quotes)
                    self.broker.sync(quotes if self.mode == "paper" else None)
                except BrokerError as sync_err:
                    sync_error_msg = sanitize_text(f"{type(sync_err).__name__}: {sync_err}")
                    logger.error("账户 sync() 异常（仍先尝试执行紧急硬止损保护出场）：%s", sync_error_msg)
                if hasattr(self.broker, "fills"):
                    for fill in self.broker.fills()[prev_fill_count:]:
                        self.journal.record("fill", fill, now=now)

            # 1) 优先撤销跳空踏空卖单与超时滞留买单
            if not sync_error_msg and not paper_swing:
                self._reconcile_stale_open_orders(now, quotes)

            # 2) 止损最高优先级：即便 sync() 抛未决 BUY 阻断异常，仍先行触发已有持仓硬止损出场
            urgent_signals = self._execute_urgent_hard_stops(
                now, quotes, kill_active, alpha_mode=alpha_mode
            )
            if sync_error_msg:
                raise BrokerError("blocked", sync_error_msg)

            intraday = self.settings.strategy_mode == "intraday"
            for sym in (self.settings.universe if intraday else ()):
                have = len(self.bar_store.closed_bars(sym, now))
                bar_start = now - (timedelta(days=5) if have < 60 else timedelta(minutes=15))
                bars = self.market.minute_bars(sym, bar_start, now)
                if bars:
                    self.bar_store.update(sym, bars, now)

            # 两种月度数学策略只展示模型提示。上一轮完整结果只能在收到之后发布。
            advisory = paper_swing and self._local_paper_lights and not is_crypto_uni
            if advisory and self._paper_lights_ready is not None:
                completed, original, refreshed_filter = self._paper_lights_ready
                if completed <= now:
                    if self.risk_filter is original:
                        self.risk_filter = refreshed_filter
                        self._paper_lights_received = completed
                    self._paper_lights_ready = None
            if self.risk_filter.needs_refresh(now):
                bg_retry_after = float(getattr(self, "_llm_bg_retry_after", 0.0) or 0.0)
                if ((pulse_mode or advisory) and not getattr(self, "_llm_bg_running", False)
                        and self._paper_lights_ready is None and time.monotonic() >= bg_retry_after):
                    original = self.risk_filter
                    worker_filter = copy(original) if advisory else original
                    if advisory:
                        # 每条风险评估不可变，映射必须单独持有。
                        worker_filter._assessments = original._assessments.copy()
                    self._llm_bg_running = True

                    def _bg_llm_refresh() -> None:
                        ref_t = now
                        try:
                            ref_t = self._clock()
                            refreshed = worker_filter.refresh(self.settings.universe, ref_t)
                            received = self._clock() if advisory else ref_t
                            if received < ref_t:
                                raise ValueError("风险提示的完成时间早于请求时间")
                            is_ok = worker_filter.is_fresh(received)
                            err_txt = getattr(worker_filter, "_last_error", "")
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
                                now=received,
                            )
                            if advisory:
                                self._paper_lights_ready = (received, original, worker_filter)
                        except Exception as llm_err:  # noqa: BLE001
                            self._llm_bg_retry_after = time.monotonic() + 60.0
                            logger.warning("后台风险提示刷新异常，60 秒后重试：%s", type(llm_err).__name__)
                            self.journal.record(
                                "llm",
                                {
                                    "mode": self.mode,
                                    "background": True,
                                    "fresh": False,
                                    "error": sanitize_text(f"{type(llm_err).__name__}: {llm_err}"),
                                    "counts": {"green": 0, "yellow": 0, "red": 0},
                                },
                                now=self._clock() if advisory else ref_t,
                            )
                        finally:
                            self._llm_bg_running = False

                    try:
                        name = "paper-llm-bg" if advisory else "pulse-llm-bg"
                        threading.Thread(target=_bg_llm_refresh, daemon=True, name=name).start()
                    except RuntimeError:
                        self._llm_bg_running = False
                        raise
                elif not (pulse_mode or advisory):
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
                        now, quotes = self._fetch_quotes(quote_syms)

            positions = self.broker.positions()
            open_orders = self.broker.open_orders()
            cash = self.broker.available_cash() if hasattr(self.broker, "available_cash") else self.broker.cash()
            stopped_out = self.broker.stopped_out_symbols() if hasattr(self.broker, "stopped_out_symbols") else set()

            visible = self._lights_visible(now)
            llm_fresh = visible and self.risk_filter.is_fresh(now)
            llm_lights = {sym: self.risk_filter.light_for(sym, now) if visible else "missing"
                          for sym in self.settings.universe}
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
                    now, quotes = self._fetch_quotes(quote_syms)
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
                if paper_swing:
                    self._last_signals.update(urgent_signals)
                if (exit_intents or entry_intents) and (time.monotonic() - t_intent > 2.0):
                    now, quotes = self._fetch_quotes(quote_syms)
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
                if intent.symbol in urgent_signals:
                    continue
                try:
                    submitted = self._execute_intent(intent, risk_state, now, stopped_out=was_stopped)
                    if not submitted:
                        rej_reason = sanitize_text(
                            str((self._last_risk_reject or {}).get("reason") or f"保护性卖出 {intent.symbol} 被拒绝")
                        )
                        cycle_exit_error = rej_reason
                        logger.error("保护性卖出 %s 未提交（阻断同周期新开仓）：%s", intent.symbol, rej_reason)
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
            # FIX-4: 入场前实时重读 KILL_SWITCH（防止耗时 LLM/行情刷新期间创建急停后仍放行 BUY）
            kill_active = is_kill_switch_active(self.kill_switch_path)
            if kill_active:
                try:
                    self.cancel_open_buy_orders_on_kill(now)
                except Exception as err:  # noqa: BLE001
                    logger.warning("KILL Switch 入场前撤买单异常：%s", err)
            if not self.safe_paused and not kill_active and not cycle_exit_error:
                entry_intents.sort(key=lambda item: (-item[0], item[1].symbol))
                for _strength, intent in entry_intents:
                    if intent.symbol in urgent_signals:
                        continue
                    if is_kill_switch_active(self.kill_switch_path):
                        kill_active = True
                        try:
                            self.cancel_open_buy_orders_on_kill(now)
                        except Exception as err:  # noqa: BLE001
                            logger.warning("KILL Switch 入场循环撤买单异常：%s", err)
                        break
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
                        avail_cap = max(0.0, float(risk_state.cash) - risk_state.open_buy_notional)
                    clamped = min(intent.desired_notional, avail_cap)
                    if clamped < intent.desired_notional:
                        intent = replace(
                            intent,
                            desired_notional=math.floor(clamped * 100 + 1e-9) / 100,
                        )
                    self._execute_intent(intent, risk_state, now, stopped_out=False)
                    kill_active = is_kill_switch_active(self.kill_switch_path)
                    risk_state = self._refresh_risk_state(now, kill_active, llm_fresh, llm_lights, quotes=quotes)
            elif cycle_exit_error and entry_intents:
                logger.warning(
                    "本周期存在保护性卖出失败 (%s)，已阻断 %d 笔新开仓意图",
                    cycle_exit_error,
                    len(entry_intents),
                )

            kill_active = is_kill_switch_active(self.kill_switch_path)
            if cycle_exit_error:
                self.consecutive_errors += 1
                if self.consecutive_errors >= 5:
                    self.safe_paused = True
            else:
                self.consecutive_errors = 0
                self.safe_paused = False
            self._last_error = cycle_exit_error
            self._last_heartbeat_at = now
            self.journal.record(
                "loop",
                {
                    **({} if suspended or cycle_exit_error or kill_active or not quotes else self._paper_evidence()),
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

        kill_active = is_kill_switch_active(self.kill_switch_path)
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
        q_map = visible_quotes(quotes or {}, now)
        positions = self.broker.positions()
        open_orders = self.broker.open_orders()
        raw_cash = float(self.broker.cash())
        gross_pos = round(
            sum(
                p.quantity * (q_map[sym].mid if (sym in q_map and q_map[sym].mid > 0) else p.avg_price)
                for sym, p in positions.items()
                if p.quantity > 0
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
            cash=raw_cash,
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
    ) -> bool:
        # FIX-4: 在进入风控闸门前就以实时 KILL_SWITCH 文件为准（绝不仅信早先构造的 RiskState）
        live_kill = is_kill_switch_active(self.kill_switch_path)
        eff_state = replace(state, kill_switch_active=True) if (live_kill and not state.kill_switch_active) else state
        decision = check_order(intent, eff_state, self.settings)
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
            return False
        assert isinstance(decision, Approved)
        if self.mode == "live":
            approval = _live_admission.get()

            def source_matches() -> bool:
                # 真实自动通道的行情与委托共用经准入的客户端，另一个自报同名的对象不能替代它。
                if isinstance(self.broker, LiveBroker):
                    if self.market is not self.broker._client or not self.broker.supports_live_venue(approval[0]):
                        return False
                return (getattr(self.market, "venue_id", None) == approval[0]
                        and getattr(getattr(self.broker, "_client", self.market), "venue_id", None) == approval[0]
                        and intent.quote.symbol == decision.symbol
                        and 0 <= intent.quote.age_seconds(now) <= self.settings.max_quote_age_s)

            if (not _grant_current(approval) or approval[1] != self.settings.strategy_mode or not approval[3]
                    or not source_matches()
                    or not 0 < self.settings.capital_usd <= approval[4][1]
                    or (decision.side != "SELL" and verified_paper_report(*approval[:2]) != approval[3])):
                self.journal.record("risk_reject", {"reason": "实盘授权缺失或模拟盘证据已变化"}, now=now)
                return False
            vault = get_vault_for_secrets_path(approval[2])
            if not vault.is_enrolled() or vault.status().get("sealed") is not False:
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
                return False
            cached_q = self._last_quotes.get(decision.symbol)
            ref_mid_price = (
                float(cached_q.mid)
                if (cached_q is not None and math.isfinite(cached_q.mid) and cached_q.mid > 0)
                else float(decision.limit_price)
            )
            vel_kwargs: dict[str, Any] = {"now": now.timestamp(), "venue": "tradfi"}
            if _callable_accepts_kwarg(self._velocity_breaker.check_and_record_order, "side"):
                vel_kwargs["side"] = decision.side
            ok_vel, vel_reason = self._velocity_breaker.check_and_record_order(
                decision.symbol,
                float(decision.limit_price),
                ref_mid_price,
                **vel_kwargs,
            )
            if not ok_vel:
                # 保护性减仓 SELL 绝不紧急零化封存金库（双重防线）
                if vault.is_enrolled() and str(decision.side).upper() != "SELL":
                    vault.seal_and_zeroize(emergency=True, reason="tradfi_velocity_breaker")
                self._last_risk_reject = {
                    "time": now.isoformat(),
                    "symbol": decision.symbol,
                    "side": decision.side,
                    "reason": vel_reason,
                }
                self.journal.record(
                    "risk_reject",
                    {"symbol": decision.symbol, "side": decision.side, "reason": vel_reason},
                    now=now,
                )
                return False
        if (self.mode == "paper" and decision.side == "BUY" and isinstance(self.broker, PaperBroker)
                and self.broker.max_gross_leverage() > 1.0 + 1e-9):
            qty = self.broker.fit_margin_buy(
                decision.symbol, decision.quantity, decision.limit_price,
                self.settings.qty_decimals if self.settings.allow_fractional else 0,
            )
            amount = qty * decision.limit_price
            if qty <= 0 or amount < self.settings.min_order_notional_usd:
                self.journal.record("risk_reject", {"symbol": decision.symbol, "reason": "模拟融资购买力不足"}, now=now)
                return False
            decision = replace(decision, quantity=qty, notional_usd=round(amount, 4))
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
            return True
        intent_hash = hashlib.sha256(
            f"{self.mode}|{decision.symbol}|{decision.side}|{decision.quantity:.6f}|{decision.limit_price:.4f}|{now.isoformat()}".encode(
                "utf-8"
            )
        ).hexdigest()[:8]
        sym_alnum = "".join(ch for ch in decision.symbol.upper() if ch.isalnum())[:8]
        side_ch = decision.side.upper()[:1]
        client_intent_id = f"pq{int(now.timestamp())}{sym_alnum}{side_ch}{intent_hash}"
        self.journal.record(
            "order_intent",
            {
                "mode": self.mode,
                "client_intent_id": client_intent_id,
                "symbol": decision.symbol,
                "side": decision.side,
                "quantity": decision.quantity,
                "limit_price": decision.limit_price,
                "session_phase": decision.session_phase,
                "reason": intent.reason,
            },
            now=now,
        )
        submit_kwargs: dict[str, Any] = {}
        if (
            decision.session_phase
            and decision.session_phase not in {"regular", "crypto_24_7"}
            and _callable_accepts_kwarg(self.broker.submit_limit, "session_phase")
        ):
            submit_kwargs["session_phase"] = decision.session_phase
        if _callable_accepts_kwarg(self.broker.submit_limit, "client_intent_id"):
            submit_kwargs["client_intent_id"] = client_intent_id

        if self.mode == "live":
            from quant_system.runtime_config import stable_execution_config

            config_stamp = _execution_stamp()

            def local_evidence() -> bool:
                return (vault.is_enrolled() and vault.status().get("sealed") is False
                        and (decision.side == "SELL" or verified_paper_report(*approval[:2]) == approval[3]))

            def authorized() -> bool:
                return (approval == _live_admission.get()
                        and stable_execution_config(lambda: local_evidence() and _grant_current(approval) and local_evidence())
                        and source_matches()
                        and 0 < self.settings.capital_usd <= approval[4][1]
                        and (decision.side == "SELL" or _live_entry_allowed(self.kill_switch_path))
                        and 0 <= intent.quote.age_seconds(self._clock()) <= self.settings.max_quote_age_s)

            def final_check() -> bool:
                return (config_stamp is not None and approval == _live_admission.get()
                        and (decision.side == "SELL" or _live_entry_allowed(self.kill_switch_path))
                        and config_stamp == _execution_stamp() and _vault_current(vault)
                        and source_matches() and 0 < self.settings.capital_usd <= approval[4][1]
                        and 0 <= intent.quote.age_seconds(self._clock()) <= self.settings.max_quote_age_s)

            if isinstance(self.broker, LiveBroker):
                submit_kwargs.update(gross_cap_usd=self.settings.capital_usd, pre_submit_check=authorized,
                                     protective_exit=decision.side == "SELL", final_check=final_check)
            elif not authorized():
                return False

        # FIX-4: 递交前在真正边界重读 KILL_SWITCH；不在网络 POST 期间持有 broker 全局锁，
        # 否则保护性 SELL 与急停撤销会排在锁后超过 1 秒。KILL 与本次递交之间的 TOCTOU
        # 由持续扫盘的急停监控在受理后再次撤销兜底，不再用锁阻塞成交保护单。
        if str(decision.side).upper() == "BUY" and is_kill_switch_active(self.kill_switch_path):
            self._last_risk_reject = {
                "time": now.isoformat(),
                "symbol": decision.symbol,
                "side": decision.side,
                "reason": "KILL_SWITCH 已激活（最终提交前复核拦截 BUY）",
            }
            self.journal.record(
                "risk_reject",
                {"symbol": decision.symbol, "side": decision.side, "reason": "kill_switch_pre_submit"},
                now=now,
            )
            return False
        with (self._broker_lock if self.mode == "paper" else contextlib.nullcontext()):
            order_id = self.broker.submit_limit(
                decision.symbol,
                decision.side,
                decision.quantity,
                decision.limit_price,
                **submit_kwargs,
            )
        if str(decision.side).upper() == "BUY":
            self._last_risk_reject = None
        if str(decision.side).upper() == "SELL" and self.settings.strategy_mode == "intraday_pulse":
            from quant_system.strategy.intraday_pulse import PulseParams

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
                "client_intent_id": client_intent_id,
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
        if (
            self.mode == "paper"
            and self.settings.strategy_mode == "intraday_pulse"
            and self._last_quotes
            and hasattr(self.broker, "sync")
        ):
            with self._broker_lock:
                prev_fills = len(self.broker.fills()) if hasattr(self.broker, "fills") else 0
                self.broker.sync(self._last_quotes)
                if hasattr(self.broker, "fills"):
                    for fill in self.broker.fills()[prev_fills:]:
                        self.journal.record("fill", fill, now=now)
        return True

    def _write_status(
        self,
        now: datetime,
        quotes: dict[str, Quote],
        kill_active: bool,
        *,
        session_open: bool,
        session_phase: str | None = None,
    ) -> dict:
        eff_quotes = visible_quotes({**self._last_quotes, **(quotes or {})}, now)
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
            closing = None
            if (not session_open and self.mode == "paper" and isinstance(self.broker, PaperBroker)
                    and positions and not positions.keys() <= eff_quotes.keys()):
                closing = self.broker.closing_values(now)
            for sym, pos in positions.items():
                q = eff_quotes.get(sym)
                if closing:
                    sym_mv = closing[1][sym]
                elif q is not None and math.isfinite(q.mid) and q.mid > 0:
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
                "llm": self.risk_filter.snapshot(now) if self._lights_visible(now) else {"fresh": False, "lights": {}},
                "vol_signal": self._last_vol_signal or None,
                "ml_model": self._last_ml_info or None,
                "calm_bull_turbo": turbo_payload,
                "experimental_v45": self._last_experimental_v45 or None,
            }
            if closing:
                payload.update(equity_source="paper_daily", equity_as_of=closing[0])
            elif self.mode == "paper" and not positions.keys() <= eff_quotes.keys():
                payload["equity_source"] = "cost_estimate"
            if scope := self._paper_evidence():
                payload["paper_scope"] = scope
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
        from quant_system.runtime_config import VENUE_PRESETS, is_crypto_venue

        venue = getattr(self.market, "venue_id", None)
        if not isinstance(venue, str) or venue not in VENUE_PRESETS:
            venue = None
        beat = self._last_heartbeat_at
        payload.update(
            venue=venue,
            domain=("crypto" if is_crypto_venue(venue) else "tradfi") if venue else None,
            heartbeat_utc=beat.astimezone(timezone.utc).isoformat() if beat and beat.utcoffset() is not None else None,
            dry_run=self.dry_run_orders,
        )
        try:
            atomic_write_json(self.status_path, payload)
        except Exception as err:  # noqa: BLE001
            logger.warning("写入状态文件 %s 失败（守护进程继续运行）：%s", self.status_path, err)
        return payload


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


def _resolve_hot_reload_target(
    latest: Any,
    *,
    pinned_venue: str | None = None,
) -> tuple[str, str, str]:
    """根据最新配置与绑定的 pinned_venue 解析热切换对比目标 (latest_venue, latest_strategy, latest_crypto_exec_mode)。

    若 pinned_venue 非空，轨道类型 (is_crypto) 必须按 pinned_venue 判断，绝不能拿看板切换到的跨轨道 venue
    把美股策略误改写成 'alpha_stock_swing' 或把加密执行模式误判为 'tradfi' 引发无限热切换死循环。
    """
    from quant_system.runtime_config import VENUE_PRESETS

    latest_v = str(getattr(latest, "venue", None) or "schwab").strip().lower()
    if latest_v not in VENUE_PRESETS:
        latest_v = "schwab"
    pinned_v = str(pinned_venue or "").strip().lower()
    track_v = pinned_v if (pinned_v and pinned_v in VENUE_PRESETS) else latest_v
    latest_is_cry = VENUE_PRESETS[track_v]["market_track"] == "crypto_spot"
    latest_exec_m = str(getattr(latest, "crypto_exec_mode", None) or "spot").strip().lower() if latest_is_cry else ""
    latest_s = str(getattr(latest, "strategy_mode", None) or DEFAULT_STRATEGY_MODE)
    if latest_is_cry and latest_s not in {"core_index", "alpha_stock_swing"}:
        latest_s = "alpha_stock_swing"
    return latest_v, latest_s, latest_exec_m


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


# 仅在交互确认及金库核验后的本次调用中有效，不能由运行配置解锁。
def auto_execution_snapshot(venue: str | None, strategy: str) -> tuple[UserRuntimeConfig, float] | None:
    """只认显式写入的自动授权。确认、每轮与最后递交使用同一份配置和额度。"""
    from quant_system import runtime_config as config

    path = Path(config.DEFAULT_RUNTIME_CONFIG_PATH)
    try:
        with config.FileLock(config._runtime_config_lock_path(path)):
            raw = config.read_strict_settings_json(path)
        if not isinstance(raw, dict):
            return None
        cfg = config.UserRuntimeConfig.from_dict(raw)
        if (not config.verified_execution_fields(raw, cfg) or (venue is not None and venue != cfg.venue)
                or cfg.execution_mode != "live" or not cfg.live_auto_trade_enabled or cfg.dry_run_orders):
            return None
        if cfg.active_domain == "crypto":
            if cfg.crypto_exec_mode != "spot" or strategy != "core_index":
                return None
            cap = cfg.futures_live_capital_cap_usd
        else:
            if cfg.strategy_mode != strategy:
                return None
            cap = cfg.live_tradfi_capital_cap_usd
        return cfg, min(100.0, cap)
    except (OSError, TypeError, ValueError, OverflowError, RecursionError):
        return None


_live_admission: ContextVar[tuple[str, str, Path, dict | None, tuple[UserRuntimeConfig, float]] | None] = ContextVar(
    "live_admission", default=None
)


def _grant_current(approval: tuple | None) -> bool:
    return bool(approval and len(approval) == 5 and approval[4] and auto_execution_snapshot(*approval[:2]) == approval[4])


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
        if mode == "live":
            approval = _live_admission.get()
            if not _grant_current(approval):
                raise ValueError("自动实盘授权已撤销、失效或配置已变化")
            rt_cfg = approval[4][0]
        else:
            rt_cfg = UserRuntimeConfig() if fake_data else load_runtime_config()
        eff_venue = (venue or rt_cfg.venue or "schwab").strip().lower()
        if mode == "live":
            spec = STRATEGY_REGISTRY.get(strategy)
            if (not approval or approval[:2] != (eff_venue, strategy) or not approval[3]
                    or fake_data or settings is not None or capital_usd is not None
                    or spec is None or spec.paper_only or approval[2] != default_secrets_path()
                    or verified_paper_report(eff_venue, strategy) != approval[3]):
                raise ValueError("实盘须经同一渠道、策略和金库的交互确认与模拟盘验收")
            vault = get_vault_for_secrets_path(approval[2])
            if not vault.is_enrolled() or vault.status().get("sealed") is not False:
                raise ValueError("实盘金库未解封")
        if eff_venue not in VENUE_PRESETS:
            eff_venue = "schwab"
        is_crypto_track = VENUE_PRESETS[eff_venue]["market_track"] == "crypto_spot"
        eff_crypto_exec_mode = str(rt_cfg.crypto_exec_mode or "spot").strip().lower() if is_crypto_track else ""

        if mode == "live" and is_crypto_track and (strategy != "core_index" or eff_crypto_exec_mode != "spot"):
            raise ValueError("加密现货实盘不能替代合约或切换策略")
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
                                    latest_v, _latest_s, raw_exec_m = _resolve_hot_reload_target(
                                        latest,
                                        pinned_venue=venue,
                                    )
                                    latest_exec_m = raw_exec_m or "tradfi"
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
            if mode == "live" and (cfg.strategy_mode != strategy or not 0 < cfg.capital_usd <= 100):
                raise ValueError("实盘策略或资金与核准范围不符")
            if mode == "live":
                cfg = replace(cfg, capital_usd=min(cfg.capital_usd, approval[4][1]))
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
                        paper_scope=paper_scope(eff_venue, cfg.strategy_mode),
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
                    if not broker.supports_live_venue(eff_venue):
                        raise ValueError("实盘客户端与已核准的交易渠道或查撤能力不符")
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
            runner._local_paper_lights = (
                mode == "paper" and not once and not fake_data and not is_crypto_track
                and _local_ollama(rt_cfg)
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
            runner.start_kill_switch_monitor(poll_interval_s=0.15)
            try:
                last_reload_check = time.monotonic()
                while True:
                    if mode == "live" and not _grant_current(approval):
                        print("自动实盘授权已变化，停止本次运行。请核对在途委托和持仓。", flush=True)
                        return 2
                    status = runner.run_cycle(force_active=fake_data)
                    print(format_status_line(status), flush=True)
                    if once:
                        return 0
                    sleep_total = max(1, int(cfg.loop_seconds))
                    for _sec_i in range(sleep_total):
                        time.sleep(1.0)
                        if (not status.get("kill_switch")) and is_kill_switch_active(runner.kill_switch_path):
                            try:
                                runner.cancel_open_buy_orders_on_kill()
                            except Exception:  # noqa: BLE001
                                pass
                            break
                        if mode == "live" and not _grant_current(approval):
                            print("自动实盘授权已变化，停止本次运行。请核对在途委托和持仓。", flush=True)
                            return 2
                        if (
                            mode == "paper"
                            and not fake_data
                            and settings is None
                            and (time.monotonic() - last_reload_check) >= 3.0
                        ):
                            last_reload_check = time.monotonic()
                            try:
                                latest = load_runtime_config()
                                latest_v, latest_s, latest_exec_m = _resolve_hot_reload_target(
                                    latest,
                                    pinned_venue=venue,
                                )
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
            finally:
                runner.stop_kill_switch_monitor()

        if not reload_requested:
            return 0
        hot_reloaded = True
