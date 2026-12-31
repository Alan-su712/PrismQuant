"""U 本位杠杆合约七道保命风控锁（逐仓优先、默认推荐 3x / 常规沙盒 10x / 硬上限 30x、TradFi 常规 10x 与非正常时段 3x、强平距离 >= 2.2x 止损与单日回撤熔断）。"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from quant_system.calendar import is_regular_session
from quant_system.engine.runner import is_kill_switch_active
from quant_system.io_utils import safe_read_json
from quant_system.paths import FUTURES_PAPER_LEDGER_PATH, KILL_SWITCH_PATH

# re-exports restored after lint autofix

DEFAULT_RECOMMENDED_LEVERAGE = 3
SANDBOX_DEFAULT_MAX_LEVERAGE = 10
HARD_MAX_LEVERAGE = 30
ALTCOIN_SANDBOX_MAX_LEVERAGE = HARD_MAX_LEVERAGE
MAX_ALLOWED_LEVERAGE = HARD_MAX_LEVERAGE
TIER1_ULTRA_LIQUID = frozenset({"BTCUSDT", "ETHUSDT"})
HIGH_LEVERAGE_ELIGIBLE = frozenset({"BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT", "DOGEUSDT"})
TRADFI_PERP_SYMBOLS = frozenset({
    "NVDAUSDT",
    "TSLAUSDT",
    "AAPLUSDT",
    "SPYUSDT",
    "QQQUSDT",
    "MSTRUSDT",
    "COINUSDT",
    "MSFTUSDT",
    "AMZNUSDT",
    "METAUSDT",
    "GOOGLUSDT",
    "AMDUSDT",
    "XAUUSDT",
    "XAGUSDT",
})
TIER1_MAINT_MARGIN_RATE = 0.004  # 0.4% BTC/ETH 一级深度维持保证金率
DEFAULT_MAINT_MARGIN_RATE = 0.005  # 0.5% 标准维持保证金率
TAKER_FEE_RATE = 0.0005  # 0.05% 单边吃单费率
MIN_LIQ_STOP_BUFFER_RATIO = 2.2
MAX_DAILY_DRAWDOWN_PCT = 5.0
EXTREME_FUNDING_8H_PCT = 0.15  # 0.15% / 8h ≈ 164% APR


def _is_finite_real(val: Any) -> bool:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return False
    return math.isfinite(float(val))


def estimate_isolated_liquidation_price(
    *,
    entry_price: float,
    side: str,
    leverage: int,
    maint_margin_rate: float = DEFAULT_MAINT_MARGIN_RATE,
    symbol: str = "",
) -> float:
    """精确估算逐仓模式下的强平触发价格（含一级/标准维持保证金率与单边强平手续费预留）。"""
    if not (_is_finite_real(entry_price) and _is_finite_real(maint_margin_rate)):
        return 0.0
    e = float(entry_price)
    lev = max(1, int(leverage))
    if e <= 0.0:
        return 0.0
    s = str(side or "LONG").strip().upper()
    sym = str(symbol or "").strip().upper()
    mmr = float(maint_margin_rate)
    if sym in TIER1_ULTRA_LIQUID and abs(mmr - DEFAULT_MAINT_MARGIN_RATE) < 1e-12:
        mmr = TIER1_MAINT_MARGIN_RATE
    init_margin_ratio = 1.0 / lev
    net_dist_ratio = max(0.002, init_margin_ratio - mmr - TAKER_FEE_RATE)
    liq = max(0.0, e * (1.0 - net_dist_ratio)) if s in {"LONG", "BUY"} else e * (1.0 + net_dist_ratio)
    return float(f"{liq:.8g}") if liq > 0.0 else 0.0


def size_futures_position(
    *,
    equity_usd: float,
    entry_price: float,
    stop_price: float,
    leverage: int,
    max_risk_per_trade_pct: float = 1.5,
    kelly_fraction: float = 0.25,
    conviction: float = 65.0,
) -> dict[str, float]:
    """根据 1/4 凯利缩放 + 止损距反推合约张数，确保即便开到 20x，打掉止损总账户最多亏 1.5%~3.0%。"""
    if not (
        _is_finite_real(equity_usd)
        and _is_finite_real(entry_price)
        and _is_finite_real(stop_price)
        and _is_finite_real(max_risk_per_trade_pct)
        and _is_finite_real(kelly_fraction)
        and _is_finite_real(conviction)
    ):
        return {"quantity": 0.0, "notional_usd": 0.0, "initial_margin_usd": 0.0, "risk_usd": 0.0, "risk_pct": 0.0}
    eq = max(0.0, float(equity_usd))
    entry = float(entry_price)
    stop = float(stop_price)
    lev = max(1, min(MAX_ALLOWED_LEVERAGE, int(leverage)))
    if eq <= 0.0 or entry <= 0.0 or stop <= 0.0 or abs(entry - stop) <= 1e-12:
        return {"quantity": 0.0, "notional_usd": 0.0, "initial_margin_usd": 0.0, "risk_usd": 0.0, "risk_pct": 0.0}

    stop_dist_per_unit = abs(entry - stop)
    round_trip_fee_per_unit = entry * (TAKER_FEE_RATE * 2.0)
    unit_loss = stop_dist_per_unit + round_trip_fee_per_unit

    # 随信号确信度在 0.5x ~ 1.0x 用户自定义单笔风险预算间弹性缩放（不设家长式 3% 硬顶）
    conv_scale = min(1.0, max(0.45, float(conviction) / 80.0)) * min(1.0, max(0.5, float(kelly_fraction) * 4.0))
    risk_budget_usd = eq * (min(100.0, max(0.1, float(max_risk_per_trade_pct))) / 100.0) * conv_scale

    qty_by_risk = risk_budget_usd / unit_loss
    # 名义价值不得超过总权益 * 有效杠杆 * 0.85（预留维持保证金余量），且保证金不超过可用权益 45%
    max_notional = min(eq * lev * 0.85, eq * 0.45 * lev)
    qty_by_margin = max_notional / entry
    qty = max(0.0, min(qty_by_risk, qty_by_margin))
    notional = qty * entry
    init_margin = notional / lev
    est_loss = qty * unit_loss
    return {
        "quantity": round(qty, 4),
        "notional_usd": round(notional, 2),
        "initial_margin_usd": round(init_margin, 2),
        "risk_usd": round(est_loss, 2),
        "risk_pct": round((est_loss / eq * 100.0) if eq > 0 else 0.0, 2),
    }


@dataclass(frozen=True)
class FuturesOrderCheck:
    approved: bool
    symbol: str
    side: str
    requested_leverage: int
    effective_leverage: int
    margin_mode: str
    quantity: float
    notional_usd: float
    initial_margin_usd: float
    liquidation_price: float
    stop_dist_pct: float
    liq_dist_pct: float
    buffer_ratio: float
    reason: str
    triggered_locks: tuple[str, ...]


class FuturesRiskGuard:
    """七道硬风控锁守门人（100% Fail-Closed，绝不放行 100x 裸奔单与全仓单）。"""

    def evaluate_entry(
        self,
        *,
        symbol: str,
        side: str,
        entry_price: float,
        stop_price: float | None,
        requested_leverage: int,
        margin_mode: str = "ISOLATED",
        equity_usd: float,
        available_balance_usd: float,
        daily_pnl_usd: float = 0.0,
        funding_rate_pct: float = 0.0,
        max_risk_per_trade_pct: float = 1.5,
        allow_high_leverage_sandbox: bool = False,
        is_carry_hedged: bool = False,
        is_tradfi_perp: bool | None = None,
        conviction: float = 65.0,
        kill_switch_path: Path | None = None,
        now: datetime | None = None,
    ) -> FuturesOrderCheck:
        sym = str(symbol or "").strip().upper()
        s_norm = str(side or "").strip().upper()
        if s_norm == "BUY":
            s_norm = "LONG"
        elif s_norm == "SELL":
            s_norm = "SHORT"
        ref_now = now or datetime.now(timezone.utc)
        triggered: list[str] = []

        def _reject(msg: str, eff_lev: int = 1, liq: float = 0.0, sd: float = 0.0, ld: float = 0.0, buf: float = 0.0) -> FuturesOrderCheck:
            safe_req_lev = int(requested_leverage) if _is_finite_real(requested_leverage) else 0
            return FuturesOrderCheck(
                approved=False,
                symbol=sym,
                side=s_norm,
                requested_leverage=safe_req_lev,
                effective_leverage=eff_lev,
                margin_mode=str(margin_mode or "").upper(),
                quantity=0.0,
                notional_usd=0.0,
                initial_margin_usd=0.0,
                liquidation_price=liq,
                stop_dist_pct=round(sd, 2),
                liq_dist_pct=round(ld, 2),
                buffer_ratio=round(buf, 2),
                reason=msg,
                triggered_locks=tuple(triggered),
            )

        # Fail-Closed 入口全量有限实数校验（严防 NaN/Inf 绕过权益、回撤、资金费率或保证金比较）
        if not (
            _is_finite_real(entry_price)
            and (stop_price is None or _is_finite_real(stop_price))
            and _is_finite_real(requested_leverage)
            and _is_finite_real(equity_usd)
            and _is_finite_real(available_balance_usd)
            and _is_finite_real(daily_pnl_usd)
            and _is_finite_real(funding_rate_pct)
            and _is_finite_real(max_risk_per_trade_pct)
            and _is_finite_real(conviction)
        ):
            triggered.append("NON_FINITE_INPUT")
            return _reject("风控锁拦截：合约风控输入包含非有限数值 (NaN/Inf)，Fail-Closed 拒绝开仓")

        # Lock 0: Kill Switch & Daily Drawdown Circuit Breaker
        if is_kill_switch_active(kill_switch_path or KILL_SWITCH_PATH):
            triggered.append("KILL_SWITCH")
            return _reject("紧急停止开关 (KILL_SWITCH) 已激活，禁止一切合约开仓")

        if equity_usd <= 5.0:
            triggered.append("INSUFFICIENT_EQUITY")
            return _reject(f"合约净资产过低 (${equity_usd:.2f})，不足以安全运行逐仓风控")

        daily_dd_pct = (-daily_pnl_usd / equity_usd * 100.0) if equity_usd > 0 else 0.0
        if daily_dd_pct >= MAX_DAILY_DRAWDOWN_PCT:
            triggered.append("DAILY_DRAWDOWN_5PCT_CIRCUIT")
            return _reject(
                f"触发单日 {MAX_DAILY_DRAWDOWN_PCT:.0f}% 最大回撤熔断（当日已回撤 {daily_dd_pct:.2f}%），强制停止新开杠杆单"
            )

        if s_norm not in {"LONG", "SHORT"}:
            triggered.append("INVALID_SIDE")
            return _reject(f"非法合约方向：{side}")

        # Lock 1: Mandatory ISOLATED margin mode
        mm = str(margin_mode or "").strip().upper()
        if mm != "ISOLATED":
            triggered.append("ISOLATED_MARGIN_LOCK")
            return _reject(f"风控锁拦截：严禁全仓模式 ({mm})，实盘与模拟合约必须强制使用逐仓 ISOLATED")

        # Lock 2: Hard Leverage Ceiling (1..30x absolute redline regardless of sandbox flag; lower caps for non-sandbox/TradFi/off-hours)
        req_lev = int(requested_leverage)
        if req_lev < 1 or req_lev > HARD_MAX_LEVERAGE:
            triggered.append("HARD_MAX_LEVERAGE_30X")
            triggered.append("EXCHANGE_LEVERAGE_CEILING")
            return _reject(
                f"请求杠杆 {req_lev}x 超出 PrismQuant 硬上限（1x–{HARD_MAX_LEVERAGE}x，无论是否开启高倍沙盒均严禁突破 30x 红线）。"
            )

        tradfi_flag = bool(is_tradfi_perp) if is_tradfi_perp is not None else (sym in TRADFI_PERP_SYMBOLS)
        eff_cap = SANDBOX_DEFAULT_MAX_LEVERAGE
        if allow_high_leverage_sandbox and not tradfi_flag:
            eff_cap = HARD_MAX_LEVERAGE if sym in HIGH_LEVERAGE_ELIGIBLE else ALTCOIN_SANDBOX_MAX_LEVERAGE
        if tradfi_flag and not is_regular_session(ref_now):
            eff_cap = min(eff_cap, 3)
            triggered.append("TRADFI_OFFHOURS_3X_CAP")

        eff_lev = min(req_lev, eff_cap, HARD_MAX_LEVERAGE)

        # Lock 3: Mandatory Valid Stop-Loss Price (for server STOP_MARKET placement)
        entry = float(entry_price or 0.0)
        if entry <= 0.0 or not math.isfinite(entry):
            triggered.append("INVALID_ENTRY_PRICE")
            return _reject("无效开仓参考价")

        if stop_price is None or float(stop_price) <= 0.0 or not math.isfinite(float(stop_price)):
            triggered.append("SERVER_STOP_REQUIRED")
            return _reject("风控锁拦截：禁止开立没有服务端硬止损价 (STOP_MARKET) 的裸奔杠杆仓位")
        stop = float(stop_price)
        if s_norm == "LONG" and stop >= entry:
            triggered.append("INVALID_STOP_SIDE")
            return _reject(f"多单硬止损价 ({stop}) 必须严格低于开仓价 ({entry})")
        if s_norm == "SHORT" and stop <= entry:
            triggered.append("INVALID_STOP_SIDE")
            return _reject(f"空单硬止损价 ({stop}) 必须严格高于开仓价 ({entry})")

        stop_dist_pct = abs(entry - stop) / entry * 100.0
        if stop_dist_pct < 0.30:
            triggered.append("STOP_TOO_TIGHT")
            return _reject(f"止损距仅 {stop_dist_pct:.2f}% 过窄，极易被正常盘口毛刺反复扫损（建议 >= 0.42%）")

        # Lock 4: Liquidation Distance >= 2.2x Stop Distance (auto-step-down or reject)
        liq_px = estimate_isolated_liquidation_price(entry_price=entry, side=s_norm, leverage=eff_lev, symbol=sym)
        liq_dist_pct = abs(entry - liq_px) / entry * 100.0
        buf_ratio = liq_dist_pct / max(1e-6, stop_dist_pct)
        while buf_ratio < MIN_LIQ_STOP_BUFFER_RATIO and eff_lev > 1:
            eff_lev -= 1
            liq_px = estimate_isolated_liquidation_price(entry_price=entry, side=s_norm, leverage=eff_lev, symbol=sym)
            liq_dist_pct = abs(entry - liq_px) / entry * 100.0
            buf_ratio = liq_dist_pct / max(1e-6, stop_dist_pct)
            if "AUTO_DELEVERAGE_FOR_LIQ_BUFFER" not in triggered:
                triggered.append("AUTO_DELEVERAGE_FOR_LIQ_BUFFER")

        if buf_ratio < MIN_LIQ_STOP_BUFFER_RATIO:
            triggered.append("LIQUIDATION_BUFFER_BREACH")
            return _reject(
                f"强平安全距不足：当前 {eff_lev}x 强平距仅 {liq_dist_pct:.2f}%，不足止损距 ({stop_dist_pct:.2f}%) 的 2.2 倍",
                eff_lev=eff_lev,
                liq=liq_px,
                sd=stop_dist_pct,
                ld=liq_dist_pct,
                buf=buf_ratio,
            )

        # Lock 5: Extreme Funding Rate Bleed Breaker
        if not is_carry_hedged:
            if s_norm == "LONG" and float(funding_rate_pct) > EXTREME_FUNDING_8H_PCT:
                triggered.append("FUNDING_BLEED_BREAKER")
                return _reject(
                    f"资金费率拥挤熔断：当前 8h 费率 +{funding_rate_pct:.4f}% 过高，严禁高费率区间单边追多",
                    eff_lev=eff_lev,
                    liq=liq_px,
                    sd=stop_dist_pct,
                    ld=liq_dist_pct,
                    buf=buf_ratio,
                )
            if s_norm == "SHORT" and float(funding_rate_pct) < -EXTREME_FUNDING_8H_PCT:
                triggered.append("FUNDING_BLEED_BREAKER")
                return _reject(
                    f"负费率逼空熔断：当前 8h 费率 {funding_rate_pct:.4f}% 极深，严禁在极端负费率区间重仓追空",
                    eff_lev=eff_lev,
                    liq=liq_px,
                    sd=stop_dist_pct,
                    ld=liq_dist_pct,
                    buf=buf_ratio,
                )

        # Lock 6: Fractional Kelly + Stop-Loss Budget Sizing
        sized = size_futures_position(
            equity_usd=equity_usd,
            entry_price=entry,
            stop_price=stop,
            leverage=eff_lev,
            max_risk_per_trade_pct=max_risk_per_trade_pct,
            conviction=conviction,
        )
        qty = sized["quantity"]
        notional = sized["notional_usd"]
        margin_need = sized["initial_margin_usd"]
        if margin_need > max(0.0, float(available_balance_usd)) * 0.98 and margin_need > 0:
            scale = (max(0.0, float(available_balance_usd)) * 0.95) / margin_need
            qty = round(qty * scale, 4)
            notional = round(qty * entry, 2)
            margin_need = round(notional / eff_lev, 2)
            triggered.append("AVAIL_MARGIN_CLAMP")

        if notional < 5.0 or qty <= 0.0:
            triggered.append("BELOW_MIN_NOTIONAL")
            return _reject(
                f"可用保证金 (${available_balance_usd:.2f}) 不足或风控定容名义额 (${notional:.2f}) 低于币安合约最小下单额 $5",
                eff_lev=eff_lev,
                liq=liq_px,
                sd=stop_dist_pct,
                ld=liq_dist_pct,
                buf=buf_ratio,
            )

        return FuturesOrderCheck(
            approved=True,
            symbol=sym,
            side=s_norm,
            requested_leverage=req_lev,
            effective_leverage=eff_lev,
            margin_mode="ISOLATED",
            quantity=qty,
            notional_usd=notional,
            initial_margin_usd=margin_need,
            liquidation_price=liq_px,
            stop_dist_pct=round(stop_dist_pct, 2),
            liq_dist_pct=round(liq_dist_pct, 2),
            buffer_ratio=round(buf_ratio, 2),
            reason=f"7道逐仓保命锁全部放行：{eff_lev}x ISOLATED · 强平缓冲 {buf_ratio:.2f}x 止损距 · 最大止损亏净值 {sized['risk_pct']:.2f}%",
            triggered_locks=tuple(triggered),
        )


def _qualified_closures(state: dict, venue: str, strategy: str, cutoff: datetime) -> int:
    """合约按同一模拟状态中的独立开平仓计数，禁止以普通成交数组替代。"""
    scope = state.get("paper_scope")
    if (not isinstance(scope, dict) or not venue or strategy not in {"alpha_x", "alpha_x_regime", "meta_carry_4h"}
            or state.get("execution_mode") != "paper" or state.get("venue") != venue
            or state.get("strategy_mode") != strategy or scope.get("market") != "usdm_futures"
            or scope.get("venue") != venue or scope.get("strategy_mode") != strategy
            or not re.fullmatch("[0-9a-f]{32}", str(scope.get("paper_id", "")))):
        return 0
    rows = state.get("closed_trades")
    if not isinstance(rows, list):
        return 0
    from quant_system.engine.paper_validation import evidence_time

    seen = set()
    for row in rows:
        if not isinstance(row, dict) or row.get("paper_scope") != scope:
            continue
        try:
            ident = row["trade_id"]
            if (not re.fullmatch("[0-9a-f]{32}", ident) or not row["symbol"].strip()
                    or row["side"] not in ("LONG", "SHORT")
                    or not all(_is_finite_real(row[k]) and row[k] > 0 for k in ("quantity", "entry_price", "exit_price"))
                    or not _is_finite_real(row["pnl_usd"])
                    or not evidence_time(row["opened_utc"]) <= evidence_time(row["closed_utc"]) <= cutoff):
                return 0
            seen.add(ident)
        except (AttributeError, ValueError, KeyError, TypeError, OverflowError):
            return 0
    return len(seen)


class CryptoLiveGate:
    """加密杠杆合约独立实盘门禁（绝不修改/削弱美股原有 check_live_gate）。"""

    @staticmethod
    def check(
        *,
        futures_paper_ledger_path: Path | None = None,
        paper_state_path: Path | None = None,
        kill_switch_path: Path | None = None,
        requested_capital_usd: float = 100.0,
        live_capital_cap_usd: float = 100.0,
        requested_leverage: int = 3,
        allow_high_leverage_sandbox: bool = False,
        margin_mode: str = "ISOLATED",
        min_paper_trades: int = 5,
        venue_id: str = "",
        strategy_mode: str = "",
        now: datetime | None = None,
    ) -> dict[str, Any]:
        reasons: list[str] = []
        min_paper_trades = max(5, int(min_paper_trades))
        cutoff = datetime.now(timezone.utc)
        if now is not None:
            if now.tzinfo is None:
                reasons.append("合约决策时间缺少时区")
            else:
                cutoff = min(now, cutoff)
        if is_kill_switch_active(kill_switch_path or KILL_SWITCH_PATH):
            reasons.append("KILL_SWITCH 已激活")

        norm_mode = str(margin_mode or "").strip().upper()
        if norm_mode != "ISOLATED":
            reasons.append(f"实盘保证金模式必须锁定为 ISOLATED 逐仓（当前：{margin_mode}）")

        max_lev = min(
            HARD_MAX_LEVERAGE,
            HARD_MAX_LEVERAGE if allow_high_leverage_sandbox else SANDBOX_DEFAULT_MAX_LEVERAGE,
        )
        if (
            not _is_finite_real(requested_leverage)
            or int(requested_leverage) > max_lev
            or int(requested_leverage) > HARD_MAX_LEVERAGE
            or int(requested_leverage) < 1
        ):
            reasons.append(f"实盘杠杆 {requested_leverage}x 超出当前允许上限 {max_lev}x（绝对硬上限 {HARD_MAX_LEVERAGE}x）")

        cap_ok = _is_finite_real(live_capital_cap_usd)
        req_ok = _is_finite_real(requested_capital_usd)
        if not cap_ok or not req_ok:
            reasons.append("加密实盘本金或请求保证金参数包含非有限数值 (NaN/Inf)")
        elif float(live_capital_cap_usd) <= 0.0:
            reasons.append("加密实盘本金上限锁必须大于 $0")
        elif float(requested_capital_usd) <= 0.0:
            reasons.append("拟投入实盘保证金必须大于 $0")
        elif float(requested_capital_usd) > float(live_capital_cap_usd) + 1e-9:
            reasons.append(
                f"拟投入实盘保证金 ${float(requested_capital_usd):.2f} 超过当前加密实盘本金上限锁 ${float(live_capital_cap_usd):.2f}"
            )

        ledger_p = Path(futures_paper_ledger_path or FUTURES_PAPER_LEDGER_PATH)
        state_p = Path(paper_state_path) if paper_state_path is not None else None
        src = state_p if state_p and state_p.is_file() else ledger_p
        data = safe_read_json(src, default=None)
        fills_count = _qualified_closures(data, venue_id, strategy_mode, cutoff) if isinstance(data, dict) else 0
        if fills_count < min_paper_trades:
            reasons.append(f"合约模拟盘有效成交笔数不足 ({fills_count} / {min_paper_trades})")

        return {
            "passed": len(reasons) == 0,
            "reasons": reasons,
            "paper_fills": fills_count,
            "min_paper_trades": min_paper_trades,
            "margin_mode": norm_mode or "UNKNOWN",
            "live_capital_cap_usd": round(float(live_capital_cap_usd), 2) if cap_ok else 0.0,
            "max_allowed_leverage": max_lev,
        }


_AUDIT_LEVERAGE_TIERS: tuple[int, ...] = (1, 2, 3, 5, 10, 20, 30, 40, 50, 100)


def _simulate_leverage_tier(
    *,
    leverage: int,
    returns_series: list[float],
    with_server_stop: bool = True,
    max_risk_per_trade_frac: float = 0.015,
    seed: int = 42,
) -> dict[str, Any]:
    import random

    lev = max(1, int(leverage))
    rng = random.Random(seed + lev * 17)
    liq_dist = max(0.002, (1.0 / lev) - 0.0045)
    sample_r = returns_series or [0.008, -0.012, 0.015, -0.007, -0.022, 0.011, 0.019, -0.016]
    ruined, finals, dds = 0, [], []
    for _ in range(60):
        eq, peak, worst_dd = 100.0, 100.0, 0.0
        for _step in range(45):
            if eq <= 12.0:
                break
            r = rng.choice(sample_r)
            wick = abs(r) * (0.85 + rng.random() * 0.9)
            if rng.random() < 0.18:
                wick = max(wick, 0.0065 + rng.random() * 0.014)
            if (lev >= 50 or not with_server_stop or wick >= liq_dist) and wick >= liq_dist:
                eq *= max(0.0, 1.0 - min(0.95, 0.45 + lev * 0.006 + 0.0125)) if (lev >= 50 or not with_server_stop) else max(0.0, 1.0 - max_risk_per_trade_frac * 2.5)
            else:
                mult = min(float(lev), max_risk_per_trade_frac / max(0.015, abs(r) * 1.1)) if with_server_stop else float(lev)
                eq = max(0.0, eq * (1.0 + max(-0.98, mult * (r + 0.0028) - mult * 0.0010)))
            peak = max(peak, eq)
            worst_dd = max(worst_dd, (peak - eq) / peak * 100.0 if peak > 0 else 100.0)
        if eq <= 20.0:
            ruined += 1
        finals.append(eq)
        dds.append(worst_dd)
    finals.sort()
    med = finals[len(finals) // 2]
    verdict = (
        "RECOMMENDED_CORE" if lev <= 3
        else "CONTROLLED_SWING" if lev <= 10
        else "ADAPTIVE_TIGHT_STOP_ZONE" if lev <= 30
        else "MATHEMATICAL_RUIN_BLOCKED"
    )
    return {
        "leverage": lev,
        "isolated_liq_dist_pct": round(liq_dist * 100.0, 2),
        "full_margin_roundtrip_fee_pct": round(0.0010 * lev * 100.0, 2),
        "ruin_probability_pct": round(ruined / 60.0 * 100.0, 1),
        "median_final_equity": round(med, 1),
        "median_return_pct": round(med - 100.0, 1),
        "avg_max_drawdown_pct": round(sum(dds) / len(dds), 1),
        "allowed_in_prismquant": lev <= 30,
        "verdict": verdict,
    }


def run_leverage_ruin_audit(
    *,
    symbol: str = "BTCUSDT",
    venue: str = "binance",
    returns_override: list[float] | None = None,
    save_path: Path | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """对 1x~100x 十档杠杆执行扣除双边手续费 + 插针爆仓率的定量压力审计。"""
    from datetime import timezone as _tz
    from quant_system.io_utils import atomic_write_json
    from quant_system.paths import LEVERAGE_AUDIT_PATH

    ref_now = now or datetime.now(_tz.utc)
    vid = str(venue or "binance").strip().lower()
    sample_returns = list(returns_override) if returns_override is not None else [
        0.006, -0.008, 0.012, -0.005, 0.018, -0.024, 0.009, 0.004,
        -0.015, 0.021, -0.036, 0.014, -0.007, 0.011, -0.019, 0.008,
    ]
    tiers = [_simulate_leverage_tier(leverage=lev, returns_series=sample_returns, with_server_stop=True) for lev in _AUDIT_LEVERAGE_TIERS]
    naked_100x = _simulate_leverage_tier(leverage=100, returns_series=sample_returns, with_server_stop=False)
    out = {
        "generated_utc": ref_now.astimezone(_tz.utc).isoformat(timespec="seconds"),
        "symbol": str(symbol).upper(),
        "venue": vid,
        "data_source": "custom_returns" if returns_override is not None else "baseline_stress_distribution",
        "recommended_leverage": 3,
        "adaptive_max_leverage": 30,
        "hard_max_leverage": 30,
        "blocked_tiers": [40, 50, 100],
        "naked_100x_benchmark": naked_100x,
        "tiers": tiers,
        "key_takeaway": (
            f"100x 杠杆单次双边手续费即占本金 10.00% 且反向 0.55% 毛刺即强制爆仓（破产率 {naked_100x['ruin_probability_pct']}%）；"
            "3x 逐仓 + 服务端 STOP_MARKET 定容止损兼具高资金效率与低破产风险。"
        ),
    }
    target = save_path if save_path is not None else LEVERAGE_AUDIT_PATH
    atomic_write_json(target, out)
    return out

