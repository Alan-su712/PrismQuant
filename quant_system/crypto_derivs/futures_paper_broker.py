"""币安 U 本位双向合约（LONG / SHORT）逐仓模拟盘引擎：真实扣除吃单手续费、结算 8h 资金费率、模拟服务端 STOP_MARKET 与逐仓强平。"""

from __future__ import annotations

import json
import math
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from quant_system.crypto_derivs.futures_risk_guard import (
    TAKER_FEE_RATE,
    FuturesOrderCheck,
    FuturesRiskGuard,
)
from quant_system.io_utils import atomic_write_json
from quant_system.paths import CRYPTO_OMNI_SCAN_PATH, FUTURES_PAPER_LEDGER_PATH


def _default_ledger(initial_capital: float = 10_000.0, now_iso: str = "") -> dict[str, Any]:
    cap = round(max(100.0, float(initial_capital)), 2)
    return {
        "schema_version": 1,
        "account_type": "BINANCE_USDM_PAPER",
        "margin_mode": "ISOLATED",
        "initial_capital_usd": cap,
        "wallet_balance_usd": cap,
        "available_balance_usd": cap,
        "realized_pnl_usd": 0.0,
        "unrealized_pnl_usd": 0.0,
        "equity_usd": cap,
        "fees_paid_usd": 0.0,
        "funding_net_usd": 0.0,
        "daily_pnl_usd": 0.0,
        "liquidations_count": 0,
        "positions": {},
        "fills": [],
        "equity_curve": [{"t": now_iso, "equity": cap, "wallet": cap}] if now_iso else [],
        "updated_utc": now_iso,
    }


def load_futures_paper_ledger(
    path: Path | None = None,
    *,
    initial_capital: float = 10_000.0,
) -> dict[str, Any]:
    target = Path(path or FUTURES_PAPER_LEDGER_PATH)
    if not target.is_file():
        return _default_ledger(initial_capital=initial_capital)
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
        if isinstance(raw, dict) and "wallet_balance_usd" in raw:
            return raw
    except Exception:  # noqa: BLE001
        pass
    return _default_ledger(initial_capital=initial_capital)


class FuturesPaperBroker:
    """支持多空双向、逐仓强平模拟与服务端硬止损的 USDⓈ-M 合约模拟盘账本。"""

    def __init__(
        self,
        ledger_path: Path | None = None,
        *,
        initial_capital: float = 10_000.0,
    ) -> None:
        self.path = Path(ledger_path or FUTURES_PAPER_LEDGER_PATH)
        self.state = load_futures_paper_ledger(self.path, initial_capital=initial_capital)
        self.guard = FuturesRiskGuard()

    def save(self) -> None:
        self._recompute_totals()
        atomic_write_json(self.path, self.state)

    def reset(self, *, initial_capital: float = 10_000.0, now: datetime | None = None) -> dict[str, Any]:
        ts = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat(timespec="seconds")
        self.state = _default_ledger(initial_capital=initial_capital, now_iso=ts)
        self.save()
        return self.state

    def _recompute_totals(self) -> None:
        positions = self.state.get("positions") or {}
        used_margin = sum(float(p.get("isolated_margin_usd") or 0.0) for p in positions.values())
        upnl = sum(float(p.get("unrealized_pnl_usd") or 0.0) for p in positions.values())
        wallet = float(self.state.get("wallet_balance_usd") or 0.0)
        self.state["unrealized_pnl_usd"] = round(upnl, 2)
        self.state["equity_usd"] = round(max(0.0, wallet + upnl), 2)
        self.state["available_balance_usd"] = round(max(0.0, wallet - used_margin), 2)

    def open_position(
        self,
        *,
        symbol: str,
        side: str,
        entry_price: float,
        stop_price: float,
        take_profit_price: float | None = None,
        requested_leverage: int = 3,
        max_risk_per_trade_pct: float = 1.5,
        allow_high_leverage_sandbox: bool = False,
        funding_rate_pct: float = 0.0,
        conviction: float = 65.0,
        reason: str = "",
        now: datetime | None = None,
    ) -> dict[str, Any]:
        ref_now = now or datetime.now(timezone.utc)
        ts = ref_now.astimezone(timezone.utc).isoformat(timespec="seconds")
        sym = str(symbol or "").strip().upper()
        positions = self.state.setdefault("positions", {})
        if sym in positions:
            return {"ok": False, "reason": f"{sym} 已存在合约持仓，逐仓单标的禁止同向叠仓", "check": None}

        self._recompute_totals()
        chk: FuturesOrderCheck = self.guard.evaluate_entry(
            symbol=sym,
            side=side,
            entry_price=entry_price,
            stop_price=stop_price,
            requested_leverage=requested_leverage,
            margin_mode="ISOLATED",
            equity_usd=float(self.state["equity_usd"]),
            available_balance_usd=float(self.state["available_balance_usd"]),
            daily_pnl_usd=float(self.state.get("daily_pnl_usd") or 0.0),
            funding_rate_pct=funding_rate_pct,
            max_risk_per_trade_pct=max_risk_per_trade_pct,
            allow_high_leverage_sandbox=allow_high_leverage_sandbox,
            conviction=conviction,
            now=ref_now,
        )
        if not chk.approved:
            return {"ok": False, "reason": chk.reason, "check": chk.__dict__}

        fee = round(chk.notional_usd * TAKER_FEE_RATE, 4)
        self.state["wallet_balance_usd"] = round(float(self.state["wallet_balance_usd"]) - fee, 4)
        self.state["realized_pnl_usd"] = round(float(self.state.get("realized_pnl_usd") or 0.0) - fee, 4)
        self.state["fees_paid_usd"] = round(float(self.state.get("fees_paid_usd") or 0.0) + fee, 4)
        self.state["daily_pnl_usd"] = round(float(self.state.get("daily_pnl_usd") or 0.0) - fee, 4)

        positions[sym] = {
            "symbol": sym,
            "side": chk.side,
            "margin_mode": "ISOLATED",
            "leverage": chk.effective_leverage,
            "quantity": chk.quantity,
            "entry_price": round(float(entry_price), 6),
            "mark_price": round(float(entry_price), 6),
            "notional_usd": chk.notional_usd,
            "isolated_margin_usd": chk.initial_margin_usd,
            "liquidation_price": chk.liquidation_price,
            "server_stop_price": round(float(stop_price), 6),
            "take_profit_price": round(float(take_profit_price), 6) if take_profit_price else None,
            "unrealized_pnl_usd": 0.0,
            "roe_pct": 0.0,
            "funding_paid_usd": 0.0,
            "opened_utc": ts,
            "reason": reason or chk.reason,
        }
        self.state.setdefault("fills", []).append({
            "time_utc": ts,
            "symbol": sym,
            "action": f"OPEN_{chk.side}",
            "quantity": chk.quantity,
            "price": round(float(entry_price), 6),
            "notional_usd": chk.notional_usd,
            "leverage": chk.effective_leverage,
            "fee_usd": fee,
            "pnl_usd": 0.0,
            "reason": reason or chk.reason,
        })
        self.state["fills"] = self.state["fills"][-250:]
        self.state["updated_utc"] = ts
        self._recompute_totals()
        self._append_curve_point(ts)
        self.save()
        return {"ok": True, "position": positions[sym], "check": chk.__dict__}

    def close_position(
        self,
        symbol: str,
        *,
        exit_price: float,
        close_reason: str = "MANUAL_CLOSE",
        liquidation: bool = False,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        sym = str(symbol or "").strip().upper()
        try:
            px = float(exit_price)
        except (TypeError, ValueError):
            return {"ok": False, "reason": f"{sym} 平仓价格无效: {exit_price}"}
        if not (math.isfinite(px) and px > 0.0):
            return {"ok": False, "reason": f"{sym} 平仓价格无效: {exit_price}"}
        positions = self.state.setdefault("positions", {})
        pos = positions.pop(sym, None)
        if pos is None:
            return {"ok": False, "reason": f"{sym} 无活跃持仓"}
        ref_now = now or datetime.now(timezone.utc)
        ts = ref_now.astimezone(timezone.utc).isoformat(timespec="seconds")

        qty = float(pos["quantity"])
        entry = float(pos["entry_price"])
        side = str(pos["side"]).upper()
        iso_margin = float(pos["isolated_margin_usd"])
        day_utc = ts[:10]
        if self.state.get("daily_pnl_day_utc") != day_utc:
            self.state["daily_pnl_usd"] = 0.0
            self.state["daily_pnl_day_utc"] = day_utc

        raw_pnl = (px - entry) * qty if side == "LONG" else (entry - px) * qty
        close_notional = qty * px
        fee = round(close_notional * (TAKER_FEE_RATE * (2.5 if liquidation else 1.0)), 4)

        if liquidation:
            # 逐仓强平：最大亏损仅限于该笔逐仓保证金，不会穿仓传染其它余额
            net_pnl = -iso_margin
            self.state["liquidations_count"] = int(self.state.get("liquidations_count") or 0) + 1
            wallet_delta = net_pnl
        else:
            net_pnl = raw_pnl - fee
            wallet_delta = net_pnl

        self.state["wallet_balance_usd"] = round(max(0.0, float(self.state["wallet_balance_usd"]) + wallet_delta), 4)
        self.state["realized_pnl_usd"] = round(float(self.state.get("realized_pnl_usd") or 0.0) + net_pnl, 4)
        self.state["fees_paid_usd"] = round(float(self.state.get("fees_paid_usd") or 0.0) + fee, 4)
        self.state["daily_pnl_usd"] = round(float(self.state.get("daily_pnl_usd") or 0.0) + net_pnl, 4)

        self.state.setdefault("fills", []).append({
            "time_utc": ts,
            "symbol": sym,
            "action": f"CLOSE_{side}" if not liquidation else f"LIQUIDATED_{side}",
            "quantity": qty,
            "price": round(px, 6),
            "notional_usd": round(close_notional, 2),
            "leverage": int(pos["leverage"]),
            "fee_usd": fee,
            "pnl_usd": round(net_pnl, 2),
            "reason": close_reason,
        })
        self.state["fills"] = self.state["fills"][-250:]
        self.state["updated_utc"] = ts
        self._recompute_totals()
        self._append_curve_point(ts)
        self.save()
        return {"ok": True, "symbol": sym, "realized_pnl_usd": round(net_pnl, 2), "close_reason": close_reason}

    def step_market_marks(
        self,
        marks: dict[str, float],
        *,
        funding_rates: dict[str, float] | None = None,
        apply_funding: bool = False,
        now: datetime | None = None,
    ) -> list[dict[str, Any]]:
        """按最新标记价更新全部活跃持仓未实现盈亏，并在触及强平价/服务端止损/止盈时自动结算。"""
        ref_now = now or datetime.now(timezone.utc)
        ts = ref_now.astimezone(timezone.utc).isoformat(timespec="seconds")
        day_utc = ts[:10]
        if self.state.get("daily_pnl_day_utc") != day_utc:
            self.state["daily_pnl_usd"] = 0.0
            self.state["daily_pnl_day_utc"] = day_utc
        events: list[dict[str, Any]] = []
        positions = self.state.get("positions") or {}

        for sym in list(positions.keys()):
            pos = positions[sym]
            raw_mark = marks.get(sym)
            try:
                px = float(raw_mark) if raw_mark is not None else float(pos.get("mark_price") or 0.0)
            except (TypeError, ValueError):
                px = 0.0
            if not (math.isfinite(px) and px > 0.0):
                fallback_px = float(pos.get("mark_price") or 0.0)
                if not (math.isfinite(fallback_px) and fallback_px > 0.0):
                    continue
                px = fallback_px
            side = str(pos["side"]).upper()
            qty = float(pos["quantity"])
            entry = float(pos["entry_price"])
            liq = float(pos["liquidation_price"])
            stop = float(pos["server_stop_price"])
            tp = pos.get("take_profit_price")

            # 1) 优先检查逐仓强平触发
            if (side == "LONG" and px <= liq) or (side == "SHORT" and px >= liq):
                res = self.close_position(sym, exit_price=liq, close_reason="ISOLATED_LIQUIDATION", liquidation=True, now=ref_now)
                events.append(res)
                continue

            # 2) 检查服务端 STOP_MARKET 触发
            if (side == "LONG" and px <= stop) or (side == "SHORT" and px >= stop):
                res = self.close_position(sym, exit_price=stop, close_reason="SERVER_STOP_MARKET", now=ref_now)
                events.append(res)
                continue

            # 3) 检查止盈触发
            if tp is not None and ((side == "LONG" and px >= float(tp)) or (side == "SHORT" and px <= float(tp))):
                res = self.close_position(sym, exit_price=float(tp), close_reason="TAKE_PROFIT_MARKET", now=ref_now)
                events.append(res)
                continue

            # 4) 可选结算一次 8h 资金费率（多头正费率付钱、空头收钱）
            if apply_funding and funding_rates and sym in funding_rates:
                fr = float(funding_rates[sym])
                if math.isfinite(fr):
                    f_delta = -(qty * px * fr) if side == "LONG" else (qty * px * fr)
                    self.state["wallet_balance_usd"] = round(max(0.0, float(self.state["wallet_balance_usd"]) + f_delta), 4)
                    self.state["funding_net_usd"] = round(float(self.state.get("funding_net_usd") or 0.0) + f_delta, 4)
                    pos["funding_paid_usd"] = round(float(pos.get("funding_paid_usd") or 0.0) + f_delta, 4)

            upnl = (px - entry) * qty if side == "LONG" else (entry - px) * qty
            iso_m = max(1e-6, float(pos["isolated_margin_usd"]))
            pos["mark_price"] = round(px, 6) if px >= 0.001 else float(f"{px:.8g}")
            pos["notional_usd"] = round(qty * px, 2)
            pos["unrealized_pnl_usd"] = round(upnl, 2)
            pos["roe_pct"] = round(upnl / iso_m * 100.0, 2)

        self.state["updated_utc"] = ts
        self._recompute_totals()
        self._append_curve_point(ts)
        self.save()
        return events

    def _append_curve_point(self, ts: str) -> None:
        curve = self.state.setdefault("equity_curve", [])
        curve.append({
            "t": ts,
            "equity": float(self.state.get("equity_usd") or 0.0),
            "wallet": float(self.state.get("wallet_balance_usd") or 0.0),
        })
        if len(curve) > 120:
            del curve[:-120]


def run_futures_paper_cycle(
    *,
    scan_snapshot: dict[str, Any] | None = None,
    ledger_path: Path | None = None,
    scan_path: Path | None = None,
    leverage: int = 3,
    max_risk_per_trade_pct: float = 1.5,
    allow_high_leverage_sandbox: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    """根据最新 6 维衍生品扫描信号对合约模拟盘执行一次盯市与自动双向建仓/平仓撮合。"""
    ref_now = now or datetime.now(timezone.utc)
    if scan_snapshot is None:
        sp = Path(scan_path or CRYPTO_OMNI_SCAN_PATH)
        if sp.is_file():
            scan_snapshot = json.loads(sp.read_text(encoding="utf-8"))
        else:
            from quant_system.crypto_derivs.omni_scanner import scan_crypto_omni_matrix

            scan_snapshot = scan_crypto_omni_matrix(pool_mode="crypto_major", save_path=sp, now=ref_now)

    rows = list((scan_snapshot or {}).get("rows") or [])
    broker = FuturesPaperBroker(ledger_path=ledger_path)

    marks = {str(r.get("symbol") or "").upper(): float(r.get("mark_price") or 0.0) for r in rows if r.get("symbol")}
    funding_r = {
        str(r.get("symbol") or "").upper(): float(r.get("funding_rate_pct") or 0.0) / 100.0
        for r in rows
        if r.get("symbol")
    }
    step_events = broker.step_market_marks(marks, funding_rates=funding_r, apply_funding=False, now=ref_now)

    # 若扫描出强方向信号 LONG/SHORT 且当前持仓未满 3 个，按 7 道风控锁开立模拟合约单
    opened: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    for r in rows:
        sig = str(r.get("signal") or "HOLD").upper()
        sym = str(r.get("symbol") or "").upper()
        mark = float(r.get("mark_price") or 0.0)
        if sig not in {"LONG", "SHORT"} or not sym or not (mark == mark and mark > 0.0 and mark != float("inf")):
            continue
        if len(broker.state.get("positions") or {}) >= 3 and sym not in (broker.state.get("positions") or {}):
            continue
        if sym in (broker.state.get("positions") or {}):
            # 若出现反向强信号先平掉旧仓
            cur_side = str(broker.state["positions"][sym].get("side") or "")
            if cur_side != sig and abs(float(r.get("direction_score") or 0.0)) >= 30.0:
                broker.close_position(
                    sym,
                    exit_price=mark,
                    close_reason=f"SIGNAL_FLIP_{sig}",
                    now=ref_now,
                )
            else:
                continue

        stop_pct = max(1.0, min(8.0, float(r.get("suggested_stop_pct") or 2.5))) / 100.0
        stop_px = mark * (1.0 - stop_pct) if sig == "LONG" else mark * (1.0 + stop_pct)
        tp_px = mark * (1.0 + stop_pct * 2.2) if sig == "LONG" else mark * (1.0 - stop_pct * 2.2)
        res = broker.open_position(
            symbol=sym,
            side=sig,
            entry_price=mark,
            stop_price=stop_px,
            take_profit_price=tp_px,
            requested_leverage=leverage,
            max_risk_per_trade_pct=max_risk_per_trade_pct,
            allow_high_leverage_sandbox=allow_high_leverage_sandbox,
            funding_rate_pct=float(r.get("funding_rate_pct") or 0.0),
            conviction=float(r.get("conviction") or 60.0),
            reason=str(r.get("rationale") or ""),
            now=ref_now,
        )
        if res.get("ok"):
            opened.append(res["position"])
        else:
            rejected.append({"symbol": sym, "reason": res.get("reason")})

    return {
        "ok": True,
        "ledger": broker.state,
        "step_events": step_events,
        "opened": opened,
        "rejected": rejected,
    }
