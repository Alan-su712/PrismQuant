"""PrismCore Alpha-X 非对称凸性执行状态机（Maker 0.02% 降费 · 1.2R 提保本 · 2.2R 减仓追踪 · MFE/MAE 归因闭环）。"""

from __future__ import annotations

import logging
import math
import os
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator

from quant_system.calendar import is_regular_session
from quant_system.crypto_derivs.futures_risk_guard import (
    HARD_MAX_LEVERAGE,
    MAX_ALLOWED_LEVERAGE,
    SANDBOX_DEFAULT_MAX_LEVERAGE,
    TRADFI_PERP_SYMBOLS,
    FuturesRiskGuard,
    estimate_isolated_liquidation_price,
)
from quant_system.io_utils import atomic_write_json, safe_read_json
from quant_system.paths import crypto_alpha_state_path, crypto_attribution_path
from quant_system.prism_core.alpha_x import meta_carry_paper
from quant_system.prism_core.alpha_x.regime_router import AlphaXSignal

# re-exports restored after lint autofix

MAKER_FEE_RATE = 0.0002  # 0.02% Post-Only 挂单费率（较 Taker 省 60%）
TAKER_FEE_RATE = 0.0005  # 0.05% 市价吃单/止损触发费率

logger = logging.getLogger(__name__)
_STATE_LOCK_GUARD = threading.Lock()
_STATE_THREAD_LOCKS: dict[str, threading.RLock] = {}
_STATE_LOCK_LOCAL = threading.local()


def _get_state_thread_rlock(key: str) -> threading.RLock:
    with _STATE_LOCK_GUARD:
        lock = _STATE_THREAD_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _STATE_THREAD_LOCKS[key] = lock
        return lock


@contextmanager
def alpha_x_state_lock(
    state_path: Path | str,
    *,
    timeout_s: float = 10.0,
    poll_s: float = 0.02,
) -> Iterator[None]:
    """跨进程 + 跨线程可重入文件锁（基于同目录 .lock），防止 30s 主周期 / 1s WS / Dashboard 并发写覆盖。"""
    lock_file = Path(state_path).resolve().with_suffix(".lock")
    lock_file.parent.mkdir(parents=True, exist_ok=True)
    key = str(lock_file).lower()

    depths: dict[str, int] | None = getattr(_STATE_LOCK_LOCAL, "depths", None)
    if depths is None:
        depths = {}
        _STATE_LOCK_LOCAL.depths = depths

    cur_depth = depths.get(key, 0)
    if cur_depth > 0:
        depths[key] = cur_depth + 1
        try:
            yield
        finally:
            depths[key] = cur_depth
        return

    t_lock = _get_state_thread_rlock(key)
    wait_s = max(0.05, float(timeout_s))
    deadline = time.monotonic() + wait_s
    if not t_lock.acquire(timeout=wait_s):
        raise TimeoutError(f"获取 alpha_x 状态线程锁超时 ({wait_s:.2f}s): {lock_file}")
    try:
        fh = lock_file.open("a+b")
        locked = False
        try:
            fh.seek(0)
            if lock_file.stat().st_size == 0:
                fh.write(b"0")
                fh.flush()
            fh.seek(0)

            if os.name == "nt":
                import msvcrt

                while True:
                    try:
                        fh.seek(0)
                        msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                        locked = True
                        break
                    except OSError:
                        if time.monotonic() >= deadline:
                            raise TimeoutError(
                                f"获取 alpha_x 状态文件锁超时 ({wait_s:.2f}s): {lock_file}"
                            ) from None
                        time.sleep(poll_s)
            else:
                import fcntl

                while True:
                    try:
                        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                        locked = True
                        break
                    except OSError:
                        if time.monotonic() >= deadline:
                            raise TimeoutError(
                                f"获取 alpha_x 状态文件锁超时 ({wait_s:.2f}s): {lock_file}"
                            ) from None
                        time.sleep(poll_s)

            depths[key] = 1
            try:
                yield
            finally:
                depths.pop(key, None)
        finally:
            if locked:
                try:
                    if os.name == "nt":
                        import msvcrt

                        fh.seek(0)
                        msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        import fcntl

                        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass
            fh.close()
    finally:
        t_lock.release()


def _default_alpha_state(
    venue_id: str,
    *,
    initial_capital_usd: float = 10_000.0,
    risk_profile: str = "standard",
    now_iso: str = "",
) -> dict[str, Any]:
    cap = round(max(20.0, float(initial_capital_usd)), 2)
    return {
        "schema_version": 2,
        "engine": "PrismCore Alpha-X",
        "venue": venue_id,
        "risk_profile": risk_profile,
        "initial_capital_usd": cap,
        "wallet_balance_usd": cap,
        "available_balance_usd": cap,
        "equity_usd": cap,
        "peak_equity_usd": cap,
        "current_drawdown_pct": 0.0,
        "max_drawdown_pct": 0.0,
        "dd_circuit_latched": False,
        "symbol_stop_cooldowns": {},
        "realized_pnl_usd": 0.0,
        "unrealized_pnl_usd": 0.0,
        "fees_paid_usd": 0.0,
        "funding_net_usd": 0.0,
        "cycles_run": 0,
        "started_utc": now_iso,
        "updated_utc": now_iso,
        "positions": {},
        "pending_live_intents": {},
        "closed_trades": [],
        "equity_curve": [{"t": now_iso, "equity": cap}] if now_iso else [],
        "last_signals": [],
    }


def load_alpha_x_state(
    venue_id: str = "binance",
    *,
    state_path: Path | None = None,
    initial_capital_usd: float = 10_000.0,
    risk_profile: str = "standard",
) -> dict[str, Any]:
    p = Path(state_path or crypto_alpha_state_path(venue_id))
    if p.is_file():
        raw = safe_read_json(p, default=None)
        if isinstance(raw, dict) and "wallet_balance_usd" in raw:
            return raw
    return _default_alpha_state(venue_id, initial_capital_usd=initial_capital_usd, risk_profile=risk_profile)


def build_attribution_report(state: dict[str, Any]) -> dict[str, Any]:
    """根据已平仓成交构建 MFE/MAE、分体制胜率与费率占比归因诊断（供 3 天模拟期调优）。"""
    all_closed = state.get("closed_trades") or []
    meta_paper = state.get("strategy_mode") == "meta_carry_4h" and state.get("execution_mode") == "paper"
    closed = [tr for tr in all_closed if not meta_paper or tr.get("funding_complete") is True]
    n = len(closed)
    init_cap = max(1.0, float(state.get("initial_capital_usd") or 10_000.0))
    cur_eq = float(state["equity_usd"]) if state.get("equity_usd") is not None else init_cap
    ret_pct = (cur_eq - init_cap) / init_cap * 100.0
    fees = float(state.get("fees_paid_usd") or 0.0)

    wins = [t for t in closed if float(t.get("pnl_usd") or 0.0) > 0]
    losses = [t for t in closed if float(t.get("pnl_usd") or 0.0) <= 0]
    win_rate = (len(wins) / n * 100.0) if n > 0 else 0.0
    avg_win = (sum(float(t["pnl_usd"]) for t in wins) / len(wins)) if wins else 0.0
    avg_loss = (abs(sum(float(t["pnl_usd"]) for t in losses)) / len(losses)) if losses else 0.0
    payoff_ratio = (avg_win / avg_loss) if avg_loss > 1e-9 else (3.0 if avg_win > 0 else 0.0)
    profit_factor = (
        sum(float(t["pnl_usd"]) for t in wins) / max(1e-9, abs(sum(float(t["pnl_usd"]) for t in losses)))
        if losses
        else (float("inf") if wins else 0.0)
    )
    avg_mfe = (sum(float(t.get("mfe_r") or 0.0) for t in closed) / n) if n > 0 else 0.0
    avg_mae = (sum(float(t.get("mae_r") or 0.0) for t in closed) / n) if n > 0 else 0.0

    by_regime: dict[str, dict[str, Any]] = {}
    for t in closed:
        rg = str(t.get("regime") or "UNKNOWN")
        rec = by_regime.setdefault(rg, {"trades": 0, "wins": 0, "pnl_usd": 0.0})
        rec["trades"] += 1
        if float(t.get("pnl_usd") or 0.0) > 0:
            rec["wins"] += 1
        rec["pnl_usd"] = round(rec["pnl_usd"] + float(t.get("pnl_usd") or 0.0), 4)
    for rec in by_regime.values():
        rec["win_rate_pct"] = round((rec["wins"] / rec["trades"] * 100.0) if rec["trades"] else 0.0, 1)

    cur_dd_pct = float(state.get("current_drawdown_pct") or 0.0)
    max_dd_pct = float(state.get("max_drawdown_pct") or 0.0)
    be_stops = sum(1 for t in closed if str(t.get("reason") or "") == "BREAKEVEN_STOP")
    suggestions: list[str] = []
    if n < 5:
        suggestions.append("样本量尚少（< 5 笔闭环成交），建议保持 72 小时连续模拟积累 MFE/MAE 归因数据。")
    else:
        if payoff_ratio < 1.1:
            suggestions.append(
                f"已实现盈亏比偏低 ({payoff_ratio:.2f} < 1.10)，建议提高保本门槛 (如 1.65R) 并收紧单笔止损风险。"
            )
        if be_stops / max(1, n) >= 0.25:
            suggestions.append(
                f"保本止损占比偏高 ({be_stops}/{n} 笔)，过早贴成本线提保本易将趋势单扫成碎利，建议启用两段式减压保护。"
            )
        if cur_dd_pct >= 12.0 or max_dd_pct >= 15.0:
            suggestions.append(
                f"权益回撤偏大 (当前 {cur_dd_pct:.1f}% / 最大 {max_dd_pct:.1f}%)，建议降低高倍杠杆并过滤低效震荡假突破。"
            )
        if avg_mfe >= 1.8 and payoff_ratio < 1.5:
            suggestions.append("平均最大有利浮盈 (MFE) 充沛但已实现盈亏比偏低，可适当放宽追踪止盈 ATR 乘数以吃满主趋势。")
        if avg_mae >= 0.85 and win_rate < 40.0:
            suggestions.append("入场后逆风回撤 (MAE) 偏大，建议提高 KER 震荡过滤阈值或改用更深限价挂单。")
        if fees > abs(cur_eq - init_cap) * 0.35 and fees > 0.5:
            suggestions.append("手续费占净变动比例偏高，保持 Maker Post-Only 挂单并避免震荡市频繁换手。")
        if not suggestions:
            suggestions.append("策略盈亏比与回撤控制均衡，可继续保持当前参数完成 72 小时样本外验证。")

    return {
        "venue": state.get("venue"),
        "risk_profile": state.get("risk_profile"),
        "initial_capital_usd": init_cap,
        "current_equity_usd": round(cur_eq, 2),
        "total_return_pct": round(ret_pct, 2),
        "current_drawdown_pct": round(float(state.get("current_drawdown_pct") or 0.0), 2),
        "max_drawdown_pct": round(float(state.get("max_drawdown_pct") or 0.0), 2),
        "realized_pnl_usd": round(float(state.get("realized_pnl_usd") or 0.0), 2),
        "closed_trades_count": len(all_closed),
        "unverified_trades_count": len(all_closed) - n,
        "win_rate_pct": round(win_rate, 1),
        "payoff_ratio": round(payoff_ratio, 2),
        "profit_factor": round(min(99.0, profit_factor), 2) if profit_factor != float("inf") else 99.0,
        "avg_mfe_r": round(avg_mfe, 2),
        "avg_mae_r": round(avg_mae, 2),
        "fees_paid_usd": round(fees, 4),
        "funding_net_usd": round(float(state.get("funding_net_usd") or 0.0), 4),
        "fee_drag_pct_of_capital": round(fees / init_cap * 100.0, 2),
        "by_regime": by_regime,
        "tuning_notes": suggestions,
        "updated_utc": state.get("updated_utc"),
    }


class ConvexityExecutionFSM:
    """非对称凸性执行状态机：支持 Maker 降费入场、1.2R 提保本、2.2R 分批追踪止盈与微账户 MIN_NOTIONAL 适配。"""

    def __init__(
        self,
        venue_id: str = "binance",
        *,
        state_path: Path | None = None,
        attribution_path: Path | None = None,
        initial_capital_usd: float = 10_000.0,
        capital_cap_usd: float | None = None,
        risk_profile: str = "standard",
        breakeven_r: float = 1.2,
        trailing_atr_mult: float = 1.8,
        maker_only_entry: bool = True,
        max_dd_stop_pct: float = 20.0,
        stop_cooldown_seconds: float = 2700.0,
        half_risk_r: float | None = None,
        breakeven_lock_r: float = 0.0,
        partial_tp_r: float = 2.2,
        stale_tradfi_hours: float = 0.0,
        stale_crypto_hours: float = 0.0,
        enable_pyramiding: bool = False,
        pyramid_trigger_r: float = 1.65,
        pyramid_add_ratio: float = 0.35,
    ) -> None:
        self.venue_id = str(venue_id or "binance").strip().lower()
        self.state_path = Path(state_path or crypto_alpha_state_path(self.venue_id))
        self.attribution_path = Path(attribution_path or crypto_attribution_path(self.venue_id))
        self.breakeven_r = max(0.6, float(breakeven_r))
        self.trailing_atr_mult = max(0.8, float(trailing_atr_mult))
        self.maker_only_entry = bool(maker_only_entry)
        self.max_dd_stop_pct = max(5.0, float(max_dd_stop_pct))
        self.stop_cooldown_seconds = max(300.0, float(stop_cooldown_seconds))
        self.half_risk_r: float | None = (
            max(0.5, float(half_risk_r)) if half_risk_r is not None else None
        )
        self.breakeven_lock_r = max(0.0, min(0.8, float(breakeven_lock_r)))
        self.partial_tp_r = max(1.5, float(partial_tp_r))
        self.stale_tradfi_hours = max(0.0, float(stale_tradfi_hours))
        self.stale_crypto_hours = max(0.0, float(stale_crypto_hours))
        self.enable_pyramiding = bool(enable_pyramiding)
        self.pyramid_trigger_r = max(1.2, float(pyramid_trigger_r))
        self.pyramid_add_ratio = max(0.10, min(0.50, float(pyramid_add_ratio)))
        self.capital_cap_usd: float | None = (
            max(0.0, float(capital_cap_usd)) if capital_cap_usd is not None else None
        )
        self.guard = FuturesRiskGuard()
        self.state = load_alpha_x_state(
            self.venue_id,
            state_path=self.state_path,
            initial_capital_usd=initial_capital_usd,
            risk_profile=risk_profile,
        )

        self._paper_scope: dict[str, str] = {}

    def bind_paper_scope(self, strategy_mode: str) -> None:
        """仅全新或同来源的合约模拟状态可计证。旧仓位不追认。"""
        expected = dict(market="usdm_futures", venue=self.venue_id, strategy_mode=strategy_mode)
        scope = self.state.get("paper_scope")
        if not self.state_path.exists() or (
            not self.state.get("positions") and not self.state.get("closed_trades")
            and not self.state.get("cycles_run") and not scope
        ):
            scope = {**expected, "paper_id": uuid.uuid4().hex}
            self.state["paper_scope"] = scope
        if (self.state.get("venue") == self.venue_id and isinstance(scope, dict)
                and all(scope.get(k) == v for k, v in expected.items())):
            self._paper_scope = dict(scope)
            self.state.update(strategy_mode=strategy_mode, execution_mode="paper")
        elif scope:
            self.state["paper_scope"] = {}

    def set_capital_cap(self, cap_usd: float | None) -> None:
        """动态更新实盘仓位定容有效本金上限（例如 min(真实账户权益, 实盘本金锁)）。"""
        self.capital_cap_usd = max(0.0, float(cap_usd)) if cap_usd is not None else None

    def reset(
        self,
        *,
        initial_capital_usd: float = 10_000.0,
        risk_profile: str = "standard",
        now: datetime | None = None,
    ) -> dict[str, Any]:
        ts = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat(timespec="seconds")
        self.state = _default_alpha_state(
            self.venue_id,
            initial_capital_usd=initial_capital_usd,
            risk_profile=risk_profile,
            now_iso=ts,
        )
        self.save()
        return self.state

    def _recompute(self) -> None:
        positions = self.state.get("positions") or {}
        used_margin = sum(float(p.get("isolated_margin_usd") or 0.0) for p in positions.values())
        upnl = sum(
            max(-max(0.0, float(p.get("isolated_margin_usd") or 0.0)), float(p.get("unrealized_pnl_usd") or 0.0))
            for p in positions.values()
        )
        wallet = float(self.state.get("wallet_balance_usd") or 0.0)
        eq = max(0.0, wallet + upnl)
        peak = max(float(self.state.get("peak_equity_usd") or eq), eq)
        dd = ((peak - eq) / peak * 100.0) if peak > 1e-9 else 0.0
        self.state["unrealized_pnl_usd"] = round(upnl, 4)
        self.state["equity_usd"] = round(eq, 4)
        self.state["peak_equity_usd"] = round(peak, 4)
        self.state["current_drawdown_pct"] = round(max(0.0, dd), 2)
        self.state["max_drawdown_pct"] = round(max(float(self.state.get("max_drawdown_pct") or 0.0), dd), 2)
        self.state["available_balance_usd"] = round(max(0.0, wallet - used_margin), 4)

    def save(self) -> None:
        self._recompute()
        atomic_write_json(self.state_path, self.state)
        atomic_write_json(self.attribution_path, build_attribution_report(self.state))

    def _meta_paper(self) -> bool:
        return self.state.get("strategy_mode") == "meta_carry_4h" and self.state.get("execution_mode") == "paper"

    def _book_value(self, value: float) -> float:
        # 现金与费用共用一笔四位金额。重算定容不能拿未舍入数与已入账数反复相减。
        return round(value, 4) if self._meta_paper() else value

    def _stale_tick(self, now: datetime) -> bool:
        # 首拍不能用加载账本的系统时间作基准。同一时刻仍可独立开仓、止损及补齐费率。
        last = self.state.get("last_position_update_utc")
        return bool(self._meta_paper() and last and now < datetime.fromisoformat(last))

    @staticmethod
    def _mark_position(pos: dict, px: float) -> None:
        qty = float(pos["quantity"])
        upnl = (px - float(pos["entry_price"])) * qty * (1 if str(pos["side"]).upper() == "LONG" else -1)
        pos["mark_price"] = round(px, 6)
        pos["notional_usd"] = round(qty * px, 2)
        pos["unrealized_pnl_usd"] = round(upnl, 4)
        pos["roe_pct"] = round(upnl / max(1e-6, float(pos["isolated_margin_usd"])) * 100.0, 2)

    def try_open_from_signal(
        self,
        sig: AlphaXSignal,
        *,
        leverage_override: int | None = None,
        max_risk_pct: float = 4.5,
        min_notional_usd: float = 5.0,
        target_notional_usd: float | None = None,
        allow_high_leverage_sandbox: bool = False,
        asset_class: str = "CRYPTO_PERP",
        max_tradfi_slots: int | None = None,
        max_slots_override: int | None = None,
        maker_entry: bool | None = None,
        funding_interval_sec: int = 28_800,
        mark_price: float | None = None,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        """校验 7 道风控与 MIN_NOTIONAL，采用 Maker 限价省费开仓。"""
        if sig.action not in {"LONG", "SHORT"}:
            return {"ok": False, "reason": "信号为观望"}
        self._recompute()
        ref_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        if self._stale_tick(ref_now):
            return {"ok": False, "reason": "开仓时刻早于已处理的持仓时刻"}
        if mark_price is not None and (type(mark_price) not in (int, float) or not math.isfinite(mark_price) or mark_price <= 0):
            return {"ok": False, "reason": "无法核实开仓标记价"}
        now_ts = ref_now.timestamp()

        # 1) 实时当前回撤三段式分级保护 + 冷静期后空仓低倍爬坑试探（打破 0 持仓永久死锁）
        cur_dd = float(self.state.get("current_drawdown_pct") or 0.0)
        positions = self.state.setdefault("positions", {})
        raw_eq = float(self.state["equity_usd"])
        init_cap = max(1.0, float(self.state.get("initial_capital_usd") or 10_000.0))
        recovery_probe = False

        if cur_dd >= self.max_dd_stop_pct:
            was_latched = bool(self.state.get("dd_circuit_latched"))
            self.state["dd_circuit_latched"] = True
            latched_ts = float(self.state.get("dd_circuit_latched_ts") or 0.0)
            if latched_ts <= 0.0:
                if was_latched and not positions:
                    # 兼容升级前已锁死的空仓旧账本：按最后一笔平仓时间推算已冷静时长
                    last_closed = (self.state.get("closed_trades") or [])[-1:]
                    if last_closed:
                        try:
                            lc_dt = datetime.fromisoformat(str(last_closed[0].get("closed_utc") or "").replace("Z", "+00:00"))
                            if lc_dt.tzinfo is None:
                                lc_dt = lc_dt.replace(tzinfo=timezone.utc)
                            latched_ts = lc_dt.timestamp()
                        except Exception:  # noqa: BLE001
                            latched_ts = now_ts
                    else:
                        latched_ts = now_ts
                else:
                    latched_ts = now_ts
                self.state["dd_circuit_latched_ts"] = round(latched_ts, 2)

            # 净盈利利润回吐冷静 5 分钟；真本金亏损冷静 30 分钟；深度超限 (>= stop+8%) 冷静 2 小时
            if cur_dd >= self.max_dd_stop_pct + 8.0:
                cool_sec = 7200.0
            elif raw_eq >= init_cap:
                cool_sec = 300.0
            else:
                cool_sec = 1800.0

            cooled_sec = now_ts - latched_ts
            can_probe = (
                len(positions) == 0
                and cooled_sec >= cool_sec
                and raw_eq >= init_cap * 0.50
                and float(sig.conviction or 0.0) >= 75.0
            )
            if can_probe:
                recovery_probe = True
            else:
                rem_m = max(1, int(round((cool_sec - cooled_sec) / 60.0))) if cooled_sec < cool_sec else 0
                if len(positions) > 0:
                    msg = f"当前实时回撤 ({cur_dd:.1f}%) 触及保护线 ({self.max_dd_stop_pct:.1f}%)，爬坑试探槽位已满"
                elif rem_m > 0:
                    msg = f"当前实时回撤 ({cur_dd:.1f}%) 触及保护线 ({self.max_dd_stop_pct:.1f}%)，冷静期剩余约 {rem_m} 分钟"
                else:
                    msg = f"当前处于空仓轻仓爬坑模式，信号确信度 ({float(sig.conviction or 0.0):.0f}) 低于 75 门槛"
                return {"ok": False, "reason": msg}
        elif bool(self.state.get("dd_circuit_latched")):
            if cur_dd <= self.max_dd_stop_pct * 0.85:
                self.state["dd_circuit_latched"] = False
                self.state["dd_circuit_latched_ts"] = 0.0
            elif len(positions) == 0 and float(sig.conviction or 0.0) >= 75.0 and raw_eq >= init_cap * 0.50:
                recovery_probe = True
            else:
                return {
                    "ok": False,
                    "reason": f"回撤熔断恢复观察中（当前 {cur_dd:.1f}%，需回落至 <= {self.max_dd_stop_pct * 0.85:.1f}% 解冻）",
                }
        dd_risk_mult = 0.25 if recovery_probe else (0.50 if cur_dd >= min(8.0, self.max_dd_stop_pct * 0.6) else 1.0)

        # 2) 同币种硬止损后，按该笔止损记录的截止时间等待。
        cd_map = self.state.setdefault("symbol_stop_cooldowns", {})
        if isinstance(cd_map, dict):
            if self._meta_paper():
                expired_syms = [k for k in cd_map if meta_carry_paper.stop_wait_over(self.state, k, ref_now)]
                cooling = sig.symbol in cd_map and sig.symbol not in expired_syms
            else:
                expired_syms = [k for k, v in cd_map.items() if float(v or 0.0) <= now_ts]
                cooling = float(cd_map.get(sig.symbol) or 0.0) > now_ts
            for k in expired_syms:
                cd_map.pop(k, None)
            if cooling:
                return {"ok": False, "reason": f"{sig.symbol} 刚触发硬止损冷却保护中，防反手连打"}

        eff_eq = min(raw_eq, self.capital_cap_usd) if self.capital_cap_usd is not None else raw_eq
        base_slots = (
            2
            if eff_eq < 200.0
            else (max(1, min(12, int(max_slots_override))) if max_slots_override is not None else 3)
        )
        max_slots = 1 if recovery_probe else base_slots
        if sig.symbol in positions or len(positions) >= max_slots:
            return {"ok": False, "reason": f"并发持仓槽位受限 ({len(positions)}/{max_slots})"}

        # 混合域槽位配额：加密+传统联合模式下限制 TRADFI_PERP 上限，始终为 7×24 加密主流保留专属槽位
        norm_asset_cls = str(asset_class or "CRYPTO_PERP").strip().upper()
        if norm_asset_cls == "TRADFI_PERP" and max_tradfi_slots is not None:
            cur_tf_cnt = sum(
                1
                for p in positions.values()
                if isinstance(p, dict) and str(p.get("asset_class") or "").upper() == "TRADFI_PERP"
            )
            if cur_tf_cnt >= max(0, int(max_tradfi_slots)):
                return {
                    "ok": False,
                    "reason": f"传统资产映射配额已满 ({cur_tf_cnt}/{int(max_tradfi_slots)})，保留其余槽位给加密主流合约",
                }

        raw_req_lev = int(leverage_override if leverage_override is not None else sig.recommended_leverage)
        if raw_req_lev < 1 or raw_req_lev > HARD_MAX_LEVERAGE:
            return {
                "ok": False,
                "reason": f"请求杠杆 {raw_req_lev}x 超出 PrismQuant 硬上限 {HARD_MAX_LEVERAGE}x",
            }
        is_tradfi = norm_asset_cls == "TRADFI_PERP" or str(sig.symbol or "").upper() in TRADFI_PERP_SYMBOLS
        lev_cap = (
            min(HARD_MAX_LEVERAGE, MAX_ALLOWED_LEVERAGE)
            if (allow_high_leverage_sandbox and not is_tradfi)
            else SANDBOX_DEFAULT_MAX_LEVERAGE
        )
        if is_tradfi and not is_regular_session(ref_now):
            lev_cap = min(lev_cap, 3)
        req_lev = max(1, min(lev_cap, raw_req_lev))

        entry = float(sig.maker_limit_price if self.maker_only_entry else sig.entry_price)
        stop = float(sig.stop_price)
        tp_price = float(sig.take_profit_price)
        r_dist = abs(entry - stop)
        if entry <= 0 or r_dist <= 1e-12:
            return {"ok": False, "reason": "无效止损距离"}

        # 计算逐仓强平距离并确保 >= 2.2x 止损距
        eff_lev = req_lev
        if recovery_probe:
            eff_lev = max(1, min(eff_lev, 3))
        elif dd_risk_mult < 1.0:
            eff_lev = max(2, min(eff_lev, max(3, eff_lev // 2 + 1)))
        stop_dist_pct = r_dist / entry * 100.0

        # 常规杠杆 (<=12x) 最低止损宽度 0.60% 防极窄止损把名义额放大到爆费
        if eff_lev <= 12 and stop_dist_pct < 0.60:
            stop_dist_pct = 0.60
            r_dist = entry * 0.006
            rr_mult = max(2.0, float(sig.expected_rr or 2.8))
            if sig.action == "LONG":
                stop = round(entry - r_dist, 6)
                if tp_price <= entry + r_dist * 1.5:
                    tp_price = round(entry + r_dist * rr_mult, 6)
            else:
                stop = round(entry + r_dist, 6)
                if tp_price >= entry - r_dist * 1.5:
                    tp_price = round(entry - r_dist * rr_mult, 6)

        liq_px = estimate_isolated_liquidation_price(
            entry_price=entry,
            side=sig.action,
            leverage=eff_lev,
            symbol=sig.symbol,
        )
        liq_dist_pct = abs(entry - liq_px) / entry * 100.0

        # 高倍杠杆 (>=25x，上限 30x) 自动启用紧致微结构止损走廊：
        # 收敛止损宽至 <= liq_dist / 2.25（下限 0.42%）并按恒定单笔净值风险反推张数，避免先爆仓或被强行降回低倍
        if eff_lev >= 25:
            max_corridor_stop_pct = max(0.42, liq_dist_pct / 2.25)
            if stop_dist_pct > max_corridor_stop_pct:
                stop_dist_pct = max_corridor_stop_pct
                r_dist = entry * (stop_dist_pct / 100.0)
                rr_mult = max(2.5, float(sig.expected_rr or 3.0))
                if sig.action == "LONG":
                    stop = round(entry - r_dist, 6)
                    tp_price = round(entry + r_dist * rr_mult, 6)
                else:
                    stop = round(entry + r_dist, 6)
                    tp_price = round(entry - r_dist * rr_mult, 6)

        while (liq_dist_pct / max(1e-6, stop_dist_pct)) < 2.2 and eff_lev > 1:
            eff_lev -= 1
            liq_px = estimate_isolated_liquidation_price(
                entry_price=entry,
                side=sig.action,
                leverage=eff_lev,
                symbol=sig.symbol,
            )
            liq_dist_pct = abs(entry - liq_px) / entry * 100.0
        if (liq_dist_pct / max(1e-6, stop_dist_pct)) < 2.2:
            return {"ok": False, "reason": "强平安全边际不足 2.2x 止损距"}

        eq = eff_eq
        avail = float(self.state["available_balance_usd"])
        if self.capital_cap_usd is not None:
            used_margin = sum(float(p.get("isolated_margin_usd") or 0.0) for p in positions.values())
            avail = min(avail, max(0.0, self.capital_cap_usd - used_margin))
        use_maker_in = self.maker_only_entry if maker_entry is None else bool(maker_entry)
        fee_rate_in = MAKER_FEE_RATE if use_maker_in else TAKER_FEE_RATE
        risk_cap = min(6.0, max(0.5, float(max_risk_pct))) / 100.0
        risk_budget_usd = eq * risk_cap * dd_risk_mult
        unit_loss = r_dist + entry * (fee_rate_in + TAKER_FEE_RATE)
        risk_cap_notional = (risk_budget_usd / unit_loss) * entry

        if target_notional_usd is not None and float(target_notional_usd) > 0.0:
            # 纯数学 CTA 精确权重定容模式：优先服从组合目标波动率名义额，同时受单笔风险预算与可用余额双重硬保护
            notional = min(float(target_notional_usd) * dd_risk_mult, risk_cap_notional)
            max_notional_by_margin = avail * 0.90 * eff_lev
            if notional > max_notional_by_margin:
                notional = max_notional_by_margin
            qty = notional / entry
        else:
            qty = risk_budget_usd / unit_loss
            notional = qty * entry

            # 保证金不得超过可用余额 45%（留足安全垫）
            max_notional_by_margin = avail * 0.45 * eff_lev
            if notional > max_notional_by_margin:
                notional = max_notional_by_margin
                qty = notional / entry

        clean_qty = round(qty, 6)
        if clean_qty <= 0.0:
            return {"ok": False, "reason": "规整后下单合约数量为 0"}
        notional = clean_qty * entry
        if notional < max(5.0, float(min_notional_usd)):
            return {
                "ok": False,
                "reason": f"风控定容名义额 ${notional:.2f} 低于交易所最低门槛 ${min_notional_usd:.1f}",
            }

        iso_margin = notional / eff_lev
        fee_usd = self._book_value(notional * fee_rate_in)
        ts = ref_now.isoformat()

        self.state["wallet_balance_usd"] = round(max(0.0, float(self.state["wallet_balance_usd"]) - fee_usd), 4)
        self.state["realized_pnl_usd"] = round(float(self.state.get("realized_pnl_usd") or 0.0) - fee_usd, 4)
        self.state["fees_paid_usd"] = round(float(self.state.get("fees_paid_usd") or 0.0) + fee_usd, 4)
        positions[sig.symbol] = {
            "symbol": sig.symbol,
            "side": sig.action,
            "regime": sig.regime,
            "leverage": eff_lev,
            "margin_mode": "ISOLATED",
            "entry_price": round(entry, 6),
            "mark_price": round(entry, 6),
            "quantity": clean_qty,
            "initial_quantity": clean_qty,
            "notional_usd": round(notional, 2),
            "isolated_margin_usd": round(iso_margin, 4),
            "initial_stop_price": round(stop, 6),
            "server_stop_price": round(stop, 6),
            "take_profit_price": round(float(tp_price), 6),
            "liquidation_price": round(liq_px, 6),
            "r_unit_price": round(r_dist, 6),
            "asset_class": norm_asset_cls,
            "half_risk_armed": False,
            "breakeven_armed": False,
            "pyramided": False,
            "partial_tp_taken": False,
            "entry_fee_usd": round(fee_usd, 4),
            "partial_realized_pnl_usd": 0.0,
            "partial_fees_usd": 0.0,
            "mfe_r": 0.0,
            "mae_r": 0.0,
            "unrealized_pnl_usd": 0.0,
            "roe_pct": 0.0,
            "opened_utc": ts,
            "funding_interval_sec": int(funding_interval_sec) if int(funding_interval_sec or 0) in {3600, 7200, 14400, 28800} else 28_800,
            "last_funding_slot": int(ref_now.timestamp()) // (int(funding_interval_sec) if int(funding_interval_sec or 0) in {3600, 7200, 14400, 28800} else 28_800),
            "last_funding_ts": int(ref_now.timestamp()),
            "entry_fee_mode": "MAKER" if use_maker_in else "TAKER",
            "rationale": sig.rationale,
        }
        if self._paper_scope:
            positions[sig.symbol].update(paper_scope=self._paper_scope, trade_id=uuid.uuid4().hex)
        if self._meta_paper():
            positions[sig.symbol]["funding_net_usd"] = 0.0
            if mark_price is not None:
                self._mark_position(positions[sig.symbol], mark_price)
            self._recompute()
        self.state["updated_utc"] = ts
        self._append_curve(ts, force_append=True)
        self.save()
        return {"ok": True, "position": positions[sig.symbol]}

    def reconcile_position_to_guard(
        self,
        symbol: str,
        *,
        effective_leverage: int,
        guard_quantity: float | None = None,
        guard_liquidation_price: float | None = None,
        min_notional_usd: float = 5.0,
    ) -> dict[str, Any]:
        """以 FuturesRiskGuard 批准结果为唯一权威，原子性校准 FSM 仓位的杠杆、数量、名义额、保证金、强平价与入场费。"""
        positions = self.state.get("positions") or {}
        pos = positions.get(symbol)
        if not isinstance(pos, dict):
            return {"ok": False, "reason": f"{symbol} 不在 FSM 持仓中，无法对齐风控参数"}
        if self._meta_paper() and (pos.get("partial_tp_taken") or pos.get("pyramided")):
            return {"ok": False, "reason": "已有分批成交，不能重新定容原始开仓"}

        eff_lev = int(effective_leverage)
        if eff_lev < 1 or eff_lev > HARD_MAX_LEVERAGE:
            return {"ok": False, "reason": f"风控有效杠杆 {eff_lev}x 非法（必须位于 1x–{HARD_MAX_LEVERAGE}x）"}
        old_lev = int(pos.get("leverage") or 0)
        # 风控对齐只能更保守（绝不把 FSM 回撤保护已主动降下的杠杆反向抬高）
        lev_clamped_below_guard = False
        if old_lev > 0 and eff_lev > old_lev:
            eff_lev = old_lev
            lev_clamped_below_guard = True

        entry = float(pos.get("entry_price") or 0.0)
        stop = float(pos.get("server_stop_price") or pos.get("initial_stop_price") or 0.0)
        side = str(pos.get("side") or "LONG").upper()
        old_qty = float(pos.get("quantity") or 0.0)
        old_margin = float(pos.get("isolated_margin_usd") or 0.0)
        old_fee = float(pos.get("entry_fee_usd") or 0.0)
        fee_mode = str(pos.get("entry_fee_mode") or "MAKER").upper()
        fee_rate_in = MAKER_FEE_RATE if fee_mode == "MAKER" else TAKER_FEE_RATE

        if entry <= 0.0 or stop <= 0.0:
            return {"ok": False, "reason": f"{symbol} 开仓价/止损价无效"}

        # 风控对齐只能更保守（绝不放大超过 FSM 原仓位或 guard 核准上限；且 guard_quantity <= 0 必须 fail-closed 拒绝）
        target_qty = old_qty
        if guard_quantity is not None:
            gq = float(guard_quantity)
            if (not math.isfinite(gq)) or gq <= 0.0:
                return {"ok": False, "reason": f"{symbol} 风控核准数量非法 ({guard_quantity})"}
            target_qty = min(old_qty, gq) if old_qty > 0.0 else gq

        clean_qty = round(float(target_qty), 6)
        if clean_qty <= 0.0:
            return {"ok": False, "reason": f"{symbol} 风控对齐后数量为 0"}

        notional = clean_qty * entry
        if notional < max(5.0, float(min_notional_usd)):
            return {"ok": False, "reason": f"{symbol} 风控对齐后名义额 ${notional:.2f} 低于最小门槛"}

        new_margin = notional / eff_lev
        # 校验调整后的保证金不超过账户可用余额与单仓 45% 安全垫（保持与 try_open_from_signal 完全一致的资金纪律）
        self._recompute()
        wallet = float(self.state.get("wallet_balance_usd") or 0.0)
        other_margin = sum(
            float(p.get("isolated_margin_usd") or 0.0)
            for s, p in positions.items()
            if s != symbol and isinstance(p, dict)
        )
        max_avail_margin = max(0.0, wallet + old_fee - other_margin)
        if self.capital_cap_usd is not None:
            max_avail_margin = min(max_avail_margin, max(0.0, float(self.capital_cap_usd) - other_margin))
        max_pos_margin = max_avail_margin * 0.45
        if new_margin > max_pos_margin + 1e-6:
            scaled_notional = max_pos_margin * eff_lev
            clean_qty = round(scaled_notional / entry, 6)
            notional = clean_qty * entry
            new_margin = notional / eff_lev
            if clean_qty <= 0.0 or notional < max(5.0, float(min_notional_usd)):
                return {
                    "ok": False,
                    "reason": f"{symbol} 按 {eff_lev}x 有效杠杆重新定容后可用保证金不足 (${max_avail_margin:.2f})",
                }

        liq_px = estimate_isolated_liquidation_price(
            entry_price=entry,
            side=side,
            leverage=eff_lev,
            symbol=symbol,
        )
        if (not lev_clamped_below_guard) and guard_liquidation_price is not None and float(guard_liquidation_price) > 0.0:
            liq_px = round(float(guard_liquidation_price), 6)
        stop_dist_pct = abs(entry - stop) / entry * 100.0
        liq_dist_pct = abs(entry - liq_px) / entry * 100.0
        if (liq_dist_pct / max(1e-6, stop_dist_pct)) < 2.2:
            return {
                "ok": False,
                "reason": f"{symbol} 对齐至 {eff_lev}x 后强平距 ({liq_dist_pct:.2f}%) 不足止损距 ({stop_dist_pct:.2f}%) 的 2.2 倍",
            }

        new_fee = self._book_value(notional * fee_rate_in)
        fee_delta = new_fee - old_fee
        self.state["wallet_balance_usd"] = round(max(0.0, wallet - fee_delta), 4)
        self.state["realized_pnl_usd"] = round(float(self.state.get("realized_pnl_usd") or 0.0) - fee_delta, 4)
        self.state["fees_paid_usd"] = round(max(0.0, float(self.state.get("fees_paid_usd") or 0.0) + fee_delta), 4)

        pos["leverage"] = eff_lev
        pos["quantity"] = clean_qty
        pos["initial_quantity"] = clean_qty
        pos["notional_usd"] = round(notional, 2)
        pos["isolated_margin_usd"] = round(new_margin, 4)
        pos["liquidation_price"] = round(liq_px, 6)
        pos["entry_fee_usd"] = round(new_fee, 4)
        if self._meta_paper():
            self._mark_position(pos, pos["mark_price"])
        self._recompute()
        if self._meta_paper():
            self._append_curve(self.state.get("last_position_update_utc") or pos["opened_utc"], force_append=True)
        self.save()
        return {"ok": True, "position": pos, "old_margin_usd": old_margin}

    def update_positions(
        self,
        marks: dict[str, float],
        atr_pcts: dict[str, float] | None = None,
        *,
        funding_rates_pct: dict[str, float] | None = None,
        funding_intervals_sec: dict[str, int] | None = None,
        funding_settlement: Callable[[str, int, int], tuple[float, float] | None] | None = None,
        mark_times_ms: dict[str, float] | None = None,
        now: datetime | None = None,
    ) -> list[dict[str, Any]]:
        """状态机演进：按真实周期(1h/4h/8h)资金费结算 -> 强平 -> 服务端止损 -> 1.2R 提保本 -> 2.2R 减仓 40% + ATR 追踪。"""
        ref_now = now or datetime.now(timezone.utc)
        ts = ref_now.astimezone(timezone.utc).isoformat()
        if self._stale_tick(ref_now):
            return []
        now_epoch = int(ref_now.timestamp())
        events: list[dict[str, Any]] = []
        positions = self.state.get("positions") or {}
        if self._meta_paper() and funding_settlement and self.state.get("closed_funding_pending"):
            for row in self.state["closed_trades"]:
                if row.get("pending_funding"):
                    meta_carry_paper.settle(self.state, row, ref_now, funding_settlement, events)
            self.state["closed_funding_pending"] = any(t.get("pending_funding") for t in self.state["closed_trades"])

        for sym in list(positions.keys()):
            pos = positions[sym]
            if isinstance(pos, dict) and bool(pos.get("pending_reconcile")):
                continue
            if pos.get("opened_utc"):
                try:
                    opened = datetime.fromisoformat(pos["opened_utc"].replace("Z", "+00:00"))
                    if opened.tzinfo is None or opened > ref_now:
                        continue
                except (ValueError, TypeError, AttributeError):
                    continue
            raw_mark = marks.get(sym)
            if self.state.get("strategy_mode") == "meta_carry_4h" and (
                type(raw_mark) not in (int, float) or not math.isfinite(raw_mark) or raw_mark <= 0
            ):
                # 同刻成交复查只带新成交的标的，不能用其余持仓的旧价触发退出或结算。
                continue
            px = float(raw_mark or pos.get("mark_price") or 0.0)
            if px <= 0.0:
                continue
            if self._meta_paper():
                stamp = (mark_times_ms or {}).get(sym, ref_now.timestamp() * 1000)
                if type(stamp) not in (int, float) or not pos.get("last_priced_ms", 0) <= stamp <= ref_now.timestamp() * 1000:
                    continue
                pos["last_priced_ms"] = stamp
            side = str(pos["side"]).upper()

            # 0) 永续合约按各标的真实结算周期 (1h/2h/4h/8h，默认 8h) 幂等资金费率结算
            raw_iv = (funding_intervals_sec or {}).get(sym) or pos.get("funding_interval_sec") or 28_800
            iv_sec = int(raw_iv) if int(raw_iv) in {3600, 7200, 14400, 28800} else 28_800
            old_iv = int(pos.get("funding_interval_sec") or 28_800)
            if old_iv not in {3600, 7200, 14400, 28800}:
                old_iv = 28_800
            cur_funding_slot = now_epoch // iv_sec
            prev_slot = pos.get("last_funding_slot")
            if prev_slot is None:
                pos["funding_interval_sec"] = iv_sec
                pos["last_funding_slot"] = cur_funding_slot
                pos["last_funding_ts"] = now_epoch
            else:
                if iv_sec != old_iv:
                    anchor_ts = int(pos.get("last_funding_ts") or (int(prev_slot) * old_iv))
                    prev_slot = anchor_ts // iv_sec
                    pos["funding_interval_sec"] = iv_sec
                    pos["last_funding_slot"] = prev_slot
                if self._meta_paper():
                    if cur_funding_slot > int(prev_slot):
                        due = pos.setdefault("pending_funding", [])
                        if isinstance(due, dict):
                            due = pos["pending_funding"] = [due]
                        for slot in range(int(prev_slot) + 1, cur_funding_slot + 1):
                            if not due or slot * iv_sec > due[-1]["ts"]:
                                due.append(dict(ts=slot * iv_sec, quantity=pos["quantity"],
                                                notional=pos["quantity"] * px, interval=iv_sec))
                        pos.update(funding_interval_sec=iv_sec, last_funding_slot=cur_funding_slot,
                                   last_funding_ts=cur_funding_slot * iv_sec)
                    if pos.get("pending_funding"):
                        meta_carry_paper.settle(self.state, pos, ref_now, funding_settlement, events,
                                                rate=(funding_rates_pct or {}).get(sym))
                elif cur_funding_slot > int(prev_slot):
                    if funding_rates_pct and sym in funding_rates_pct:
                        max_slots = max(3, min(12, int(28_800 // iv_sec) * 3))
                        slots_passed = min(max_slots, cur_funding_slot - int(prev_slot))
                        pos["funding_interval_sec"] = iv_sec
                        pos["last_funding_slot"] = cur_funding_slot
                        pos["last_funding_ts"] = cur_funding_slot * iv_sec
                        rate_dec = float(funding_rates_pct.get(sym) or 0.0) / 100.0
                        if abs(rate_dec) > 1e-9:
                            cur_notional = float(pos["quantity"]) * px
                            f_cash = (
                                (-cur_notional * rate_dec * slots_passed)
                                if side == "LONG"
                                else (cur_notional * rate_dec * slots_passed)
                            )
                            self.state["wallet_balance_usd"] = round(
                                max(0.0, float(self.state["wallet_balance_usd"]) + f_cash), 4
                            )
                            self.state["funding_net_usd"] = round(
                                float(self.state.get("funding_net_usd") or 0.0) + f_cash, 4
                            )
                            self.state["realized_pnl_usd"] = round(
                                float(self.state.get("realized_pnl_usd") or 0.0) + f_cash, 4
                            )
                            events.append({
                                "event": "FUNDING_SETTLED",
                                "symbol": sym,
                                "funding_usd": round(f_cash, 4),
                                "slots": slots_passed,
                                "funding_interval_sec": iv_sec,
                            })

            entry = float(pos["entry_price"])
            r_unit = max(1e-9, float(pos["r_unit_price"]))
            cur_r = ((px - entry) / r_unit) if side == "LONG" else ((entry - px) / r_unit)

            # 更新 MFE / MAE 归因极值
            pos["mfe_r"] = round(max(float(pos.get("mfe_r") or 0.0), max(0.0, cur_r)), 2)
            pos["mae_r"] = round(max(float(pos.get("mae_r") or 0.0), max(0.0, -cur_r)), 2)

            liq = float(pos["liquidation_price"])
            stop = float(pos["server_stop_price"])
            tp = float(pos["take_profit_price"])

            # 1) 逐仓强平
            if (side == "LONG" and px <= liq) or (side == "SHORT" and px >= liq):
                events.append(
                    self._close_full(
                        sym,
                        exit_price=liq,
                        reason="ISOLATED_LIQUIDATION",
                        liquidated=True,
                        ts=ts,
                        trigger_price=liq,
                    )
                )
                continue

            # 2) 服务端硬止损 / 保本止损 / 追踪止损触发（市价止损须按真实穿损市价成交，不得抹掉跳空亏损）
            if (side == "LONG" and px <= stop) or (side == "SHORT" and px >= stop):
                reason = "TRAILING_STOP_PROFIT" if pos.get("partial_tp_taken") else ("BREAKEVEN_STOP" if pos.get("breakeven_armed") else "SERVER_STOP_MARKET")
                fill_px = min(stop, px) if side == "LONG" else max(stop, px)
                events.append(
                    self._close_full(
                        sym,
                        exit_price=fill_px,
                        reason=reason,
                        liquidated=False,
                        ts=ts,
                        trigger_price=stop,
                    )
                )
                continue

            # 3) 达到最终大目标止盈（限价止盈保持挂单成交价）
            if (side == "LONG" and px >= tp) or (side == "SHORT" and px <= tp):
                events.append(
                    self._close_full(
                        sym,
                        exit_price=tp,
                        reason="TARGET_TP_FULL",
                        liquidated=False,
                        ts=ts,
                        trigger_price=tp,
                    )
                )
                continue

            # 3b) 僵死持仓时间止损 (TIME_STOP_STALE)：释放横盘死资金槽位
            opened_raw = str(pos.get("opened_utc") or "")
            if opened_raw and (self.stale_tradfi_hours > 0.0 or self.stale_crypto_hours > 0.0):
                try:
                    opened_dt = datetime.fromisoformat(opened_raw.replace("Z", "+00:00"))
                    if opened_dt.tzinfo is None:
                        opened_dt = opened_dt.replace(tzinfo=timezone.utc)
                    age_hours = max(0.0, (ref_now - opened_dt).total_seconds() / 3600.0)
                except Exception:  # noqa: BLE001
                    age_hours = 0.0
                is_tf_pos = str(pos.get("asset_class") or "").upper() == "TRADFI_PERP"
                if (
                    is_tf_pos
                    and self.stale_tradfi_hours > 0.0
                    and age_hours >= self.stale_tradfi_hours
                    and (not pos.get("breakeven_armed"))
                    and (not pos.get("partial_tp_taken"))
                    and cur_r < 0.50
                ):
                    events.append(self._close_full(sym, exit_price=px, reason="TIME_STOP_STALE", liquidated=False, ts=ts))
                    continue
                if (
                    (not is_tf_pos)
                    and self.stale_crypto_hours > 0.0
                    and age_hours >= self.stale_crypto_hours
                    and (not pos.get("partial_tp_taken"))
                    and (-0.30 <= cur_r <= 0.40)
                ):
                    events.append(self._close_full(sym, exit_price=px, reason="TIME_STOP_STALE", liquidated=False, ts=ts))
                    continue

            # 4a) 两段式保护阶段 1：浮盈 >= half_risk_r (如 1.10R) 先将硬止损从 -1.0R 收窄至 -0.45R（留出回调呼吸空间）
            if (
                self.half_risk_r is not None
                and (not pos.get("half_risk_armed"))
                and (not pos.get("breakeven_armed"))
                and cur_r >= self.half_risk_r
            ):
                reduced_stop = round(entry - 0.45 * r_unit, 6) if side == "LONG" else round(entry + 0.45 * r_unit, 6)
                if (side == "LONG" and reduced_stop > float(pos["server_stop_price"])) or (
                    side == "SHORT" and reduced_stop < float(pos["server_stop_price"])
                ):
                    pos["server_stop_price"] = reduced_stop
                    pos["half_risk_armed"] = True
                    events.append({"event": "HALF_RISK_ARMED", "symbol": sym, "new_stop": reduced_stop, "r": round(cur_r, 2)})

            # 4b) 两段式保护阶段 2：浮盈 >= 保本阈值 -> 自动上移止损至保本/锁盈位（告别过早贴成本线扫渣）
            hi_lev_cap = 1.25 if self.breakeven_r >= 1.5 else 0.95
            eff_be_r = min(self.breakeven_r, hi_lev_cap) if int(pos.get("leverage") or 3) >= 25 else self.breakeven_r
            if (not pos.get("breakeven_armed")) and cur_r >= eff_be_r:
                if self.breakeven_lock_r > 0.0:
                    lock_px = (
                        max(entry * 1.0018, entry + r_unit * self.breakeven_lock_r)
                        if side == "LONG"
                        else min(entry * 0.9982, entry - r_unit * self.breakeven_lock_r)
                    )
                else:
                    lock_px = entry * 1.0018 if side == "LONG" else entry * 0.9982
                pos["server_stop_price"] = round(lock_px, 6)
                pos["breakeven_armed"] = True
                events.append({"event": "BREAKEVEN_ARMED", "symbol": sym, "new_stop": pos["server_stop_price"], "r": round(cur_r, 2)})

            # 4c) 赢家顺势安全加仓（Winner Pyramiding）：仅在底仓已锁保本且浮盈 >= pyramid_trigger_r (1.65R) 时加仓 +35%，
            # 并同步抬高保护止损至新均价安全缓冲之外，数学上确保合并仓位零本金风险
            if (
                self.enable_pyramiding
                and bool(pos.get("breakeven_armed"))
                and (not pos.get("pyramided"))
                and (not pos.get("partial_tp_taken"))
                and self.pyramid_trigger_r <= cur_r < self.partial_tp_r
                and float(self.state.get("current_drawdown_pct") or 0.0) < 8.0
            ):
                old_qty = float(pos["quantity"])
                add_qty = round(old_qty * self.pyramid_add_ratio, 6)
                lev_p = max(1, int(pos.get("leverage") or 2))
                add_notional = add_qty * px
                add_margin = add_notional / lev_p
                avail_now = float(self.state.get("available_balance_usd") or 0.0)
                if add_qty > 0.0 and add_notional >= 5.0 and avail_now >= add_margin * 1.25:
                    add_fee_rate = MAKER_FEE_RATE if self.maker_only_entry else TAKER_FEE_RATE
                    add_fee = add_notional * add_fee_rate
                    new_qty = round(old_qty + add_qty, 6)
                    new_entry = (old_qty * entry + add_qty * px) / max(1e-12, new_qty)
                    safe_stop = (
                        max(float(pos["server_stop_price"]), new_entry * 1.0022)
                        if side == "LONG"
                        else min(float(pos["server_stop_price"]), new_entry * 0.9978)
                    )
                    # 安全校验：抬升后止损位必须严格位于当前价保护侧，否则跳过
                    if (side == "LONG" and safe_stop < px * 0.998) or (side == "SHORT" and safe_stop > px * 1.002):
                        self.state["wallet_balance_usd"] = round(
                            max(0.0, float(self.state["wallet_balance_usd"]) - add_fee), 4
                        )
                        self.state["realized_pnl_usd"] = round(
                            float(self.state.get("realized_pnl_usd") or 0.0) - add_fee, 4
                        )
                        self.state["fees_paid_usd"] = round(
                            float(self.state.get("fees_paid_usd") or 0.0) + add_fee, 4
                        )
                        pos["quantity"] = new_qty
                        pos["entry_price"] = round(new_entry, 6)
                        pos["isolated_margin_usd"] = round(float(pos["isolated_margin_usd"]) + add_margin, 4)
                        pos["server_stop_price"] = round(safe_stop, 6)
                        pos["liquidation_price"] = round(
                            estimate_isolated_liquidation_price(
                                entry_price=pos["entry_price"],
                                side=side,
                                leverage=lev_p,
                            ),
                            6,
                        )
                        pos["entry_fee_usd"] = round(float(pos.get("entry_fee_usd") or 0.0) + add_fee, 4)
                        pos["pyramided"] = True
                        pos["pyramid_add_qty"] = add_qty
                        pos["pyramid_add_price"] = round(px, 6)
                        entry = float(pos["entry_price"])
                        cur_r = ((px - entry) / r_unit) if side == "LONG" else ((entry - px) / r_unit)
                        self._recompute()
                        events.append({
                            "event": "PYRAMID_ADD_35PCT",
                            "symbol": sym,
                            "side": side,
                            "add_ratio_pct": round(self.pyramid_add_ratio * 100.0, 1),
                            "add_quantity": add_qty,
                            "new_quantity": new_qty,
                            "new_entry_price": pos["entry_price"],
                            "new_stop": pos["server_stop_price"],
                            "new_liquidation_price": pos["liquidation_price"],
                            "fee_usd": round(add_fee, 4),
                            "fee_mode": "MAKER" if self.maker_only_entry else "TAKER",
                        })

            # 5) 浮盈 >= partial_tp_r (默认 2.2R) -> 减仓 40% 锁定已实现利润，剩余 60% 开启 ATR 吊灯移动追踪
            if (not pos.get("partial_tp_taken")) and cur_r >= self.partial_tp_r:
                old_qty = float(pos["quantity"])
                close_qty = round(old_qty * 0.40, 6)
                if 0.0 < close_qty < old_qty:
                    raw_pnl = ((px - entry) * close_qty) if side == "LONG" else ((entry - px) * close_qty)
                    # 市价部分减仓按真实 Taker 吃单费率记账（不再低估为 Maker 费率）
                    fee = self._book_value(close_qty * px * TAKER_FEE_RATE)
                    net = self._book_value(raw_pnl - fee)
                    self.state["wallet_balance_usd"] = round(max(0.0, float(self.state["wallet_balance_usd"]) + net), 4)
                    self.state["realized_pnl_usd"] = round(float(self.state["realized_pnl_usd"]) + net, 4)
                    self.state["fees_paid_usd"] = round(float(self.state["fees_paid_usd"]) + fee, 4)
                    pos["partial_realized_pnl_usd"] = round(float(pos.get("partial_realized_pnl_usd") or 0.0) + net, 4)
                    pos["partial_fees_usd"] = round(float(pos.get("partial_fees_usd") or 0.0) + fee, 4)
                    if self._meta_paper():
                        pos["partial_exit_notional_usd"] = close_qty * px
                    new_qty = round(old_qty - close_qty, 6)
                    rem_ratio = new_qty / max(1e-12, old_qty)
                    pos["quantity"] = new_qty
                    pos["isolated_margin_usd"] = round(float(pos["isolated_margin_usd"]) * rem_ratio, 4)
                    pos["partial_tp_taken"] = True
                    events.append({
                        "event": "PARTIAL_TP_40PCT",
                        "symbol": sym,
                        "side": side,
                        "quantity": close_qty,
                        "closed_quantity": close_qty,
                        "remaining_quantity": new_qty,
                        "realized_usd": round(net, 3),
                        "fee_usd": round(fee, 4),
                        "r": round(cur_r, 2),
                    })

            # 6) 已启动追踪止盈后，持续随价格推进止损位（绝不回撤）
            if pos.get("partial_tp_taken"):
                atr_p = max(0.5, float((atr_pcts or {}).get(sym) or 1.2)) / 100.0
                trail_dist = px * atr_p * self.trailing_atr_mult
                if side == "LONG":
                    cand = round(px - trail_dist, 6)
                    if cand > float(pos["server_stop_price"]):
                        pos["server_stop_price"] = cand
                else:
                    cand = round(px + trail_dist, 6)
                    if cand < float(pos["server_stop_price"]):
                        pos["server_stop_price"] = cand

            self._mark_position(pos, px)

        self.state["updated_utc"] = ts
        self._recompute()
        has_trade_event = any(
            ev.get("event") in {"CLOSED", "PYRAMID_ADD_35PCT", "PARTIAL_TP_40PCT"}
            for ev in events
        )
        self._append_curve(ts, force_append=has_trade_event)
        self.save()
        return events

    def _close_full(
        self,
        symbol: str,
        *,
        exit_price: float,
        reason: str,
        liquidated: bool,
        ts: str,
        trigger_price: float | None = None,
    ) -> dict[str, Any]:
        pos = self.state["positions"].pop(symbol)
        qty = float(pos["quantity"])
        entry = float(pos["entry_price"])
        side = str(pos["side"]).upper()
        iso_m = float(pos["isolated_margin_usd"])
        raw_pnl = ((exit_price - entry) * qty) if side == "LONG" else ((entry - exit_price) * qty)
        # 主动触发的全仓平仓（止损/强平/目标止盈/超时换仓）统一按保守 Taker 费率计费，不低估摩擦
        fee_rate = MAKER_FEE_RATE if (not liquidated and "MAKER" in reason.upper()) else TAKER_FEE_RATE
        fee = self._book_value(qty * exit_price * fee_rate)
        net = -iso_m if liquidated else self._book_value(raw_pnl - fee)

        self.state["wallet_balance_usd"] = round(max(0.0, float(self.state["wallet_balance_usd"]) + net), 4)
        self.state["realized_pnl_usd"] = round(float(self.state["realized_pnl_usd"]) + net, 4)
        self.state["fees_paid_usd"] = round(float(self.state["fees_paid_usd"]) + fee, 4)
        if liquidated or reason == "SERVER_STOP_MARKET":
            try:
                close_dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
                if close_dt.tzinfo is None:
                    close_dt = close_dt.replace(tzinfo=timezone.utc)
            except Exception:  # noqa: BLE001
                close_dt = datetime.now(timezone.utc)
            cd_map = self.state.setdefault("symbol_stop_cooldowns", {})
            if isinstance(cd_map, dict):
                # 四小时模拟盘的决定可能落在分钟末的最后一毫秒。
                cd_map[symbol] = round(close_dt.timestamp() + self.stop_cooldown_seconds, 6 if self._meta_paper() else 2)

        partial_pnl = float(pos.get("partial_realized_pnl_usd") or 0.0)
        partial_fee = float(pos.get("partial_fees_usd") or 0.0)
        entry_fee = float(pos.get("entry_fee_usd") or 0.0)
        # 资金费已按期入钱包。这里只计入整笔归因，禁止再次扣款。
        funding = float(pos.get("funding_net_usd") or 0.0) if self._meta_paper() else 0.0
        total_trade_pnl = round(partial_pnl + net - entry_fee + funding, 4)
        total_trade_fee = round(entry_fee + partial_fee + fee, 4)
        entry_notional = abs(qty * entry)
        exit_notional = abs(qty * exit_price)
        entry_fee_mode = str(pos.get("entry_fee_mode") or "MAKER").upper()
        eff_trigger = (
            float(trigger_price)
            if (trigger_price is not None and math.isfinite(float(trigger_price)) and float(trigger_price) > 0.0)
            else float(exit_price)
        )
        realized_slippage_bps = (
            round(max(0.0, abs(float(exit_price) - eff_trigger) / max(1e-12, eff_trigger) * 10_000.0), 4)
            if eff_trigger > 0.0
            else 0.0
        )
        rec = {
            "symbol": symbol,
            "side": side,
            "regime": pos.get("regime"),
            "leverage": pos.get("leverage"),
            "quantity": round(qty, 6),
            "entry_price": entry,
            "exit_price": round(exit_price, 6),
            "trigger_price": round(eff_trigger, 6),
            "realized_slippage_bps": realized_slippage_bps,
            "notional_usd": round(entry_notional, 4),
            "exit_notional_usd": round(exit_notional, 4),
            "entry_fee_mode": entry_fee_mode,
            "partial_pnl_usd": round(partial_pnl, 4),
            "final_leg_pnl_usd": round(net, 4),
            "pnl_usd": total_trade_pnl,
            "fee_usd": total_trade_fee,
            "mfe_r": pos.get("mfe_r", 0.0),
            "mae_r": pos.get("mae_r", 0.0),
            "reason": reason,
            "closed_utc": ts,
        }
        if self._meta_paper():
            complete = "funding_net_usd" in pos and not pos.get("pending_funding") and not pos.get("funding_incomplete")
            rec.update(funding_complete=complete, funding_net_usd=funding if complete else None)
            if pos.get("pending_funding"):
                self.state["closed_funding_pending"] = True
                rec.update(pending_funding=pos["pending_funding"], funding_recorded_usd=pos.get("funding_net_usd"),
                           funding_incomplete=bool(pos.get("funding_incomplete")))
            if pos.get("partial_tp_taken") and "partial_exit_notional_usd" in pos:
                initial = float(pos["initial_quantity"]) + float(pos.get("pyramid_add_qty", 0.0))
                rec.update(initial_quantity=initial, notional_usd=round(initial * entry, 4),
                           exit_notional_usd=round(exit_notional + pos["partial_exit_notional_usd"], 4),
                           partial_exit_notional_usd=round(pos["partial_exit_notional_usd"], 4))
            if reason.startswith("META_CARRY_"):
                self._recompute()
                self._append_curve(ts, force_append=True)
        if self._paper_scope and pos.get("paper_scope") == self._paper_scope:
            rec.update(trade_id=pos["trade_id"], opened_utc=pos["opened_utc"])
            if rec.get("funding_complete", True):
                rec["paper_scope"] = self._paper_scope
        self.state.setdefault("closed_trades", []).append(rec)
        self.state["closed_trades"] = self.state["closed_trades"][-300:]
        return {"event": "CLOSED", "status": "CLOSED", **rec}

    def _append_curve(self, ts: str, *, force_append: bool = False) -> None:
        curve = self.state.setdefault("equity_curve", [])
        eq_val = round(float(self.state.get("equity_usd") or 0.0), 4)
        if self._meta_paper():
            # 单日回撤跨零点重置。昨收至今首笔的跳空仍计入今天，历史总回撤另行保留。
            today = datetime.fromisoformat(ts).astimezone(timezone.utc).date().isoformat()
            day = self.state.get("meta_carry_day")
            if not day or day["date"] != today:
                prior = day["last"] if day else max(self.state["initial_capital_usd"], self.state["peak_equity_usd"])
                day = self.state["meta_carry_day"] = {"date": today, "peak": prior, "max_loss": 0.0}
            day["last"] = eq_val
            day["peak"] = max(day["peak"], eq_val)
            if day["peak"] > 0:
                day["max_loss"] = max(day["max_loss"], (day["peak"] - eq_val) / day["peak"])
            self.state["last_position_update_utc"] = ts
            if curve and curve[-1]["t"] == ts:
                curve[-1]["equity"] = eq_val
                return
        if curve and not force_append:
            last = curve[-1]
            if isinstance(last, dict) and last.get("t"):
                try:
                    t_prev = datetime.fromisoformat(str(last["t"]).replace("Z", "+00:00"))
                    t_cur = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
                    if t_prev.tzinfo is None:
                        t_prev = t_prev.replace(tzinfo=timezone.utc)
                    if t_cur.tzinfo is None:
                        t_cur = t_cur.replace(tzinfo=timezone.utc)
                    if 0.0 <= (t_cur - t_prev).total_seconds() < 60.0:
                        # 保留桶起始锚定时间戳 last["t"]，仅原地刷新 equity，防止 1s 连续心跳永远推迟下一分钟采样点
                        last["equity"] = eq_val
                        return
                except Exception:  # noqa: BLE001
                    pass
        curve.append({"t": ts, "equity": eq_val})
        if len(curve) > 240:
            del curve[:-240]
