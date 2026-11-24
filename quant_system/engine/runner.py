"""主运行循环：60 秒一次行情采集、LLM 风险刷新、策略评估与风控下单。"""

from __future__ import annotations

import inspect
import json
import logging
import math
import os
import tempfile
import time
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Sequence

from quant_system.broker.base import BrokerError, Quote
from quant_system.broker.live_broker import LiveBroker
from quant_system.broker.paper_broker import PaperBroker
from quant_system.calendar import ET, is_regular_session
from quant_system.config import (
    DEFAULT_STRATEGY_MODE,
    PAPER_DEFAULT_CAPITAL_USD,
    Settings,
    settings_for_strategy,
)
from quant_system.data.bars import Bar, BarStore, filter_closed_daily_bars
from quant_system.engine.journal import Journal, sanitize_text
from quant_system.llm.risk_filter import LLMRiskFilter
from quant_system.options.live_vol_signal import (
    LiveVolMonitor,
    compute_vol_signal,
    vol_signal_to_dict,
)
from quant_system.paths import (
    ALPHA_STATE_PATH,
    KILL_SWITCH_PATH,
    LOGS_DIR,
    PAPER_LEDGER_PATH,
    PAPER_LOCK_PATH,
    STATUS_PATH,
    SWING_STATE_PATH,
)
from quant_system.risk.gate import Approved, OrderIntent, Rejected, RiskState, check_order
from quant_system.strategy.alpha_ml_scorer import (
    MLModelState,
    fit_causal_ridge_from_bars,
    predict_ml_score_bonus,
)
from quant_system.strategy import alpha_stock_swing as alpha_stock_swing_mod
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
from quant_system.strategy.intraday_trend import IntradayTrendStrategy
from quant_system.strategy.registry import STRATEGY_REGISTRY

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


def _fallback_calm_bull_multiplier(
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
    ) -> None:
        if mode not in {"paper", "live"}:
            raise ValueError(f"未知模式：{mode}")
        self.mode = mode
        self.broker = broker
        self.market = market_client
        self.strategy = strategy or IntradayTrendStrategy()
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
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self.bar_store = BarStore(maxlen=400)
        self.consecutive_errors = 0
        self.safe_paused = False
        self._last_error: str = ""
        self._last_heartbeat_at: datetime | None = None
        self._last_signals: dict[str, dict] = {}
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
            alpha_mode = self.settings.strategy_mode == "alpha_stock_swing"
            quote_syms = (
                list(dict.fromkeys((*self.settings.universe, ALPHA_BENCHMARK_SYMBOL)))
                if alpha_mode
                else self.settings.universe
            )
            quotes = self.market.quotes(quote_syms)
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
            stopped_out = self.broker.stopped_out_symbols() if hasattr(self.broker, "stopped_out_symbols") else set()

            llm_fresh = self.risk_filter.is_fresh(now)
            llm_lights = {sym: self.risk_filter.light_for(sym, now) for sym in self.settings.universe}
            risk_state = self._refresh_risk_state(now, kill_active, llm_fresh, llm_lights, quotes=quotes)

            exit_intents: list[tuple[OrderIntent, bool]] = []
            entry_intents: list[tuple[float, OrderIntent]] = []
            self._last_signals = {}

            if alpha_mode:
                exit_intents, entry_intents, self._last_signals = self._alpha_swing_intents(
                    now, quotes, positions, open_orders, cash, stopped_out, llm_lights, llm_fresh
                )
                # 顺风杠杆倍数已在 _alpha_swing_intents 同步至 broker，下单前立即刷新 RiskState
                risk_state = self._refresh_risk_state(now, kill_active, llm_fresh, llm_lights, quotes=quotes)
            elif not intraday:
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
                risk_state = self._refresh_risk_state(now, kill_active, llm_fresh, llm_lights, quotes=quotes)

            # 再执行入场：信号强度高者优先，并按最新可用现金/模拟购买力钳制金额，避免后序标的被误拒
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
                        intent = OrderIntent(
                            symbol=intent.symbol,
                            side=intent.side,
                            quote=intent.quote,
                            desired_notional=math.floor(clamped * 100 + 1e-9) / 100,
                            desired_quantity=intent.desired_quantity,
                            reason=intent.reason,
                            sell_quantity=intent.sell_quantity,
                            reference_price=intent.reference_price,
                        )
                    self._execute_intent(intent, risk_state, now, stopped_out=False)
                    risk_state = self._refresh_risk_state(now, kill_active, llm_fresh, llm_lights, quotes=quotes)

            self.consecutive_errors = 0
            self.safe_paused = False
            self._last_error = ""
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

        return self._write_status(now, quotes, kill_active, session_open=True)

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

    def _load_daily_bars_cached(self, symbols: Sequence[str], now: datetime, today_et: str, history_days: int) -> dict[str, list[Bar]]:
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
                    closed = filter_closed_daily_bars(raw, now)
                except Exception:  # noqa: BLE001
                    closed = []
                # 绝不缓存空结果：临时网络抖动失败的标的下个周期必须自动重试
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
        """高弹性美股 20 股波段择时 V2 主逻辑：实时波动率盾牌 + 波动率自适应控仓 + 分钟级 VWAP 微结构 + 因果 Ridge ML 影子观察。"""
        s = self.settings
        params = AlphaParams(max_positions=s.max_positions)
        et_now = now.astimezone(ET)
        today_et = et_now.strftime("%Y-%m-%d")

        spec = STRATEGY_REGISTRY.get(s.strategy_mode)
        history_days = spec.history_days if spec and spec.history_days > 0 else 760
        all_syms = list(dict.fromkeys((*s.universe, ALPHA_BENCHMARK_SYMBOL)))
        bars_map = self._load_daily_bars_cached(all_syms, now, today_et, history_days)

        # V2.1 波动率与期权期限结构风控盾牌
        if self._vol_monitor is None:
            self._vol_monitor = LiveVolMonitor(allow_network=(type(self.market).__name__ == "SchwabClient"))
        vol_sig = compute_vol_signal(None, None, None, as_of=today_et, source="default")
        try:
            vol_sig = self._vol_monitor.get_signal(now)
        except Exception:  # noqa: BLE001
            pass
        self._last_vol_signal = vol_signal_to_dict(vol_sig)
        eff_vix_ratio = float(vol_sig.term_ratio) if (vol_sig.term_ratio and vol_sig.term_ratio > 0) else 0.92

        # V2.2 每日一次严格因果 Walk-Forward Ridge ML 拟合（仅使用 t + 10 < N 历史样本）
        if self._ml_model_day != today_et and bars_map.get(ALPHA_BENCHMARK_SYMBOL):
            self._ml_model_day = today_et
            try:
                vix_hist_map = self._vol_monitor.vix_ratio_by_day(today_et)
            except Exception:  # noqa: BLE001
                vix_hist_map = {}
            try:
                self._ml_model = fit_causal_ridge_from_bars(
                    bars_map,
                    s.universe,
                    bench_symbol=ALPHA_BENCHMARK_SYMBOL,
                    vix_ratio_by_day=vix_hist_map,
                    as_of=now,
                )
            except Exception:  # noqa: BLE001
                self._ml_model = None
            if self._ml_model is not None:
                self._last_ml_info = {
                    "mode": "shadow",
                    "fitted": bool(self._ml_model.fitted),
                    "n_samples": int(self._ml_model.n_samples),
                    "as_of_day": self._ml_model.as_of_day,
                    "train_ic": float(self._ml_model.train_ic),
                }
            else:
                self._last_ml_info = {
                    "mode": "shadow",
                    "fitted": False,
                    "n_samples": 0,
                    "as_of_day": today_et,
                    "train_ic": 0.0,
                }

        # 读取并更新持仓最高价水位线与日内开盘/高点
        state = self._read_alpha_state()
        pos_meta: dict[str, dict] = dict(state.get("positions") or {})
        day_meta: dict[str, dict] = dict(state.get("intraday") or {})
        if state.get("day") != today_et:
            day_meta = {}
        for sym in s.universe:
            q = quotes.get(sym)
            if q is None or q.mid <= 0:
                continue
            rec = day_meta.get(sym)
            if rec is None:
                day_meta[sym] = {"open": q.mid, "high": q.mid}
            else:
                rec["high"] = max(float(rec.get("high") or q.mid), q.mid)

        bench_q = quotes.get(ALPHA_BENCHMARK_SYMBOL)
        regime_kwargs: dict = {
            "live_price": bench_q.mid if (bench_q and bench_q.mid > 0) else None,
            "params": params,
        }
        if "vix_level" in inspect.signature(evaluate_market_regime).parameters:
            regime_kwargs["vix_level"] = vol_sig.vix
        regime = evaluate_market_regime(
            bars_map.get(ALPHA_BENCHMARK_SYMBOL) or [],
            **regime_kwargs,
        )

        # V3 模拟盘专属顺风 1.35x 加速 / 期限倒挂 0.78x 防卫（实盘永久锁死 allow_margin=False）
        allow_margin = (
            self.mode == "paper"
            and s.mode == "paper"
            and bool(getattr(s, "paper_calm_bull_margin_enabled", False))
        )
        mult_fn = getattr(alpha_stock_swing_mod, "compute_calm_bull_multiplier", _fallback_calm_bull_multiplier)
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

        # V4.5 实验数学流形 & 自进化基因舱（在线因果遥测、尾部传染顺风阻尼与 WDRO/CSEvo 权重；异常自动回退 V3）
        exp_mode = str(getattr(params, "experimental_mode", "off"))
        genome_path = self.alpha_state_path.parent / "evolved_genome.json"
        exp_engine = None
        exp_last_di = -1
        exp_lcb_by_sym: dict[str, float] = {}
        if exp_mode != "off":
            try:
                from quant_system.experimental.quantum_lab_pipeline import ExperimentalV45Engine

                cache_key = (
                    today_et,
                    exp_mode,
                    str(genome_path),
                    round(float(vol_sig.vix), 2) if vol_sig.vix is not None else None,
                    round(float(vol_sig.term_ratio), 3) if vol_sig.term_ratio is not None else None,
                    tuple((sym, len(bars_map.get(sym) or [])) for sym in all_syms),
                )
                if self._exp_engine is None or self._exp_cache_key != cache_key:
                    eng = ExperimentalV45Engine(experimental_mode=exp_mode)
                    tel = eng.compute_live_telemetry(
                        bars_map,
                        bench_symbol=ALPHA_BENCHMARK_SYMBOL,
                        vix_level=vol_sig.vix,
                        vix_term_ratio=vol_sig.term_ratio,
                        state_path=genome_path,
                    )
                    self._exp_engine = eng
                    self._exp_cache_key = cache_key
                    self._last_experimental_v45 = tel
                exp_engine = self._exp_engine
                if exp_engine is not None and exp_engine.feature_bank is not None:
                    exp_last_di = int(exp_engine.feature_bank.get("T", 0)) - 1
                    if exp_last_di >= 0:
                        target_gross_mult = float(
                            exp_engine.modulate_leverage_multiplier(
                                target_gross_mult,
                                di=exp_last_di,
                                reg_state=regime.state,
                            )
                        )
            except Exception as exp_err:  # noqa: BLE001
                logger.warning("V4.5 实验自进化引擎异常，已自动安全回退至 V3 规则：%s", exp_err)
                exp_engine = None
                exp_last_di = -1

        if allow_margin and target_gross_mult > max_cfg_lev:
            target_gross_mult = max_cfg_lev
        if not allow_margin and target_gross_mult > 1.0:
            target_gross_mult = 1.0
        if hasattr(self.broker, "set_max_gross_leverage"):
            self.broker.set_max_gross_leverage(max(1.0, target_gross_mult) if allow_margin else 1.0)

        snapshots = {}
        ml_meta_by_sym: dict[str, tuple[float, float]] = {}
        for sym in s.universe:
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
            if self._ml_model is not None and self._ml_model.fitted:
                ml_pred, ml_shadow_bonus = predict_ml_score_bonus(
                    self._ml_model,
                    base_snap,
                    regime,
                    vix_term_ratio=eff_vix_ratio,
                )
            # 样本外滚动实证表明短周期 Ridge 加减分会降低夏普，故仅作影子/观察记录，不改写活跃排序打分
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

        # 仅清理既未持仓也无未成交买单的旧水位线，保留在途买单的 DIP_REVERSAL / TREND_LEADER 标签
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

        cands_prelim = rank_alpha_candidates(
            snapshots, held_symbols=set(held) | open_buy, stopped_out=stopped_out, llm_lights=llm_lights
        )
        # V2.3 轻量级 1 分钟盘中微结构分析（仅聚焦持仓 + 前 5 候选，最多 8 只，失败绝不阻断主循环）
        micro_map: dict[str, IntradayMicrostructure] = {}
        if hasattr(self.market, "minute_bars"):
            focus_syms = list(dict.fromkeys([*held.keys(), *[c.symbol for c in cands_prelim[:5]]]))[:8]
            session_open_dt = datetime(et_now.year, et_now.month, et_now.day, 9, 30, tzinfo=ET)
            for sym in focus_syms:
                try:
                    existing_today = [
                        b for b in self.bar_store.closed_bars(sym, now)
                        if b.timestamp.astimezone(ET).date() == et_now.date()
                    ]
                    m_start = (now - timedelta(minutes=15)) if len(existing_today) >= 5 else session_open_dt
                    if m_start > now:
                        m_start = now - timedelta(minutes=15)
                    mbars = self.market.minute_bars(sym, m_start, now)
                    if mbars:
                        self.bar_store.update(sym, mbars, now)
                    closed_m = self.bar_store.closed_bars(sym, now)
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
                self.journal.record(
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

        raw_cash = float(self.broker.cash())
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

        # 2.5 自动降杠杆减仓（DELEVERAGE_TRIM）：目标总仓位倍数下降且总市值超出目标 >3% 时按比例减仓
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
                    self.journal.record(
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

        # 3. 强弱轮动换仓：若非熊市满仓且无待卖单，持有超过 3 天且跌出前 40%（至少第 8 名）的弱股被领先 >=20 分的新龙头替换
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
                self.journal.record(
                    "signal", {"symbol": weakest_sym, "action": "SELL", "exit_type": "ROTATE_OUT", "reason": reason_rot}, now=now
                )

        # 4. 入场狙击（先卖后买；ScorePower / 逆波动率满仓分配 + 模拟盘顺风 1.35x 加速 + 期限倒挂主动降仓）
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
                norm_weights = compute_normalized_slot_weights(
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
            for cand in buyable_cands:
                sym = cand.symbol
                slot_w = norm_weights.get(sym, 0.0)
                if slot_w <= 0.0:
                    continue
                light = llm_lights.get(sym, "missing")
                q = quotes[sym]
                micro_c = micro_map.get(sym)
                size_mult = 0.5 if light == "yellow" else 1.0
                if use_margin_bp:
                    base_eq = max(equity, s.capital_usd)
                    cap = base_eq * s.max_position_pct * max(1.0, target_gross_mult) * size_mult
                    eff_max_order = max(
                        s.max_order_notional_usd,
                        base_eq * s.max_position_pct * max(1.0, target_gross_mult),
                    )
                else:
                    cap = s.capital_usd * s.max_position_pct * size_mult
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
                self.journal.record(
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
                round(self.broker.margin_interest_paid(), 2)
                if hasattr(self.broker, "margin_interest_paid")
                else 0.0
            ),
            "label": (
                "1.35× 顺风加速"
                if target_gross_mult > 1.01
                else ("0.78× 期限防卫" if target_gross_mult < 0.99 else "1.00× 标准满仓")
            ),
        }
        self._last_calm_bull_turbo = calm_bull_turbo

        _atomic_write_json(
            self.alpha_state_path,
            {
                "day": today_et,
                "regime": regime.state,
                "regime_reason": regime.reason,
                "positions": pos_meta,
                "intraday": day_meta,
                "vol_signal": self._last_vol_signal,
                "ml_model": self._last_ml_info,
                "calm_bull_turbo": calm_bull_turbo,
                "experimental_v45": self._last_experimental_v45 or None,
                "updated_at": now.isoformat(),
            },
        )
        return exits, entries, signals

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
        spec = STRATEGY_REGISTRY.get(s.strategy_mode)
        history_days = spec.history_days if spec and spec.history_days > 0 else 430
        bars_by_symbol: dict[str, list[Bar]] = {}
        for sym in s.universe:
            key = (sym, today_et)
            if key not in self._daily_bars_cache:
                raw = self.market.daily_bars(sym, now - timedelta(days=history_days), now)
                closed = filter_closed_daily_bars(raw, now)
                if closed:
                    self._daily_bars_cache[key] = closed
            bars_by_symbol[sym] = self._daily_bars_cache.get(key, [])
        if spec is None or spec.target_fn is None:
            return {}
        weights = spec.target_fn(bars_by_symbol, list(held))
        if weights:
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
        raw_cash = float(self.broker.cash())
        pos_mv = 0.0
        for sym, pos in positions.items():
            q = quotes.get(sym)
            px = q.mid if (q and q.mid > 0) else (pos.avg_price or 0.0)
            pos_mv += pos.quantity * px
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
            "kill_switch": kill_active,
            "safe_paused": self.safe_paused,
            "consecutive_errors": self.consecutive_errors,
            "last_error": self._last_error,
            "cash": round(raw_cash, 4),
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
            "vol_signal": self._last_vol_signal or None,
            "ml_model": self._last_ml_info or None,
            "calm_bull_turbo": turbo_payload,
            "experimental_v45": self._last_experimental_v45 or None,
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
    err_detail = f"（{str(status.get('last_error') or '')[:80]}）" if (status.get("consecutive_errors") and status.get("last_error")) else ""
    return (
        f"[{status.get('updated_et', '')}] {mode}/{status.get('strategy_mode', '')} {sess}"
        f"｜权益 ${float(status.get('equity', 0.0)):.2f}｜现金 ${float(status.get('cash', 0.0)):.2f}"
        f"｜持仓 {len(status.get('positions') or {})} 只｜挂单 {len(status.get('open_orders') or [])} 笔"
        f"{kill}{err}{paused}{err_detail}"
    )


def _acquire_single_instance_lock(lock_path: Path):
    """获取进程级独占文件锁，防止意外双开两个模拟盘进程互相覆盖 ledger.json。"""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fh = lock_path.open("a+b")
    try:
        fh.seek(0, os.SEEK_END)
        if fh.tell() == 0:
            fh.write(b"0")
            fh.flush()
        fh.seek(0)
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        return None
    return fh


def _release_single_instance_lock(fh) -> None:
    if fh is None:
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


def run(
    mode: str = "paper",
    *,
    once: bool = False,
    fake_data: bool = False,
    strategy: str | None = None,
    settings: Settings | None = None,
    capital_usd: float | None = None,
) -> int:
    if mode not in {"paper", "live"}:
        raise ValueError(f"不支持的运行模式：{mode}")
    lock_fh = None
    if mode == "paper" and not once and not fake_data:
        lock_fh = _acquire_single_instance_lock(PAPER_LOCK_PATH)
        if lock_fh is None:
            print("检测到已有模拟盘进程正在运行，已拒绝重复启动（请勿同时开两个模拟盘窗口）。", flush=True)
            return 2
    if settings is not None:
        cfg = (
            replace(settings, mode=mode, paper_calm_bull_margin_enabled=False, paper_max_gross_leverage=1.0)
            if mode != "paper"
            else settings
        )
    elif mode == "paper":
        paper_cap = PAPER_DEFAULT_CAPITAL_USD if capital_usd is None else float(capital_usd)
        cfg = settings_for_strategy(strategy or DEFAULT_STRATEGY_MODE, capital_usd=paper_cap, mode="paper")
    else:
        cfg = settings_for_strategy(strategy or DEFAULT_STRATEGY_MODE, mode="live")

    if fake_data:
        if mode != "paper":
            raise ValueError("只有 paper 模式允许 --fake-data 演练")
        import tempfile as _tempfile
        from quant_system.llm.deepseek_client import DeepSeekClient

        market = FakeMarketFeed(cfg.universe)
        broker = PaperBroker(
            PAPER_LEDGER_PATH,
            initial_capital=cfg.capital_usd,
            max_gross_leverage=(
                cfg.paper_max_gross_leverage if cfg.paper_calm_bull_margin_enabled else 1.0
            ),
            margin_rate_annual=cfg.paper_margin_rate_annual,
        )
        fake_dir = Path(_tempfile.mkdtemp(prefix="aiq-fake-"))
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
    else:
        from quant_system.broker.schwab_client import SchwabClient

        client = SchwabClient()
        market = client
        risk_filter = LLMRiskFilter(settings=cfg)
        if mode == "paper":
            broker = PaperBroker(
                PAPER_LEDGER_PATH,
                initial_capital=cfg.capital_usd,
                max_gross_leverage=(
                    cfg.paper_max_gross_leverage if cfg.paper_calm_bull_margin_enabled else 1.0
                ),
                margin_rate_annual=cfg.paper_margin_rate_annual,
            )
        else:
            broker = LiveBroker(client)

    runner = TradingRunner(
        mode=mode,
        broker=broker,
        market_client=market,
        risk_filter=risk_filter,
        settings=cfg,
        vol_monitor=LiveVolMonitor(allow_network=(not fake_data)),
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
    finally:
        _release_single_instance_lock(lock_fh)
