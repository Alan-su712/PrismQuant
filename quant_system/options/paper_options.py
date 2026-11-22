"""限定风险美股期权模拟盘撮合与账本（OptionsPaperBroker）。

硬性安全铁律：
1. 零融资（ZERO MARGIN）：每笔价差必须全额锁死最大亏损抵押金 `collateral = (width - net_credit) * 100 * qty`，自由现金绝不允许为负；
2. 严禁裸卖空（ZERO NAKED SHORTS）：仅允许同时成对开仓的限定风险垂直价差（long_strike < short_strike）；
3. 机械化风控退出：50% 止盈 / 14 DTE 平仓 / 2x 权利金止损 / 到期结算。
"""

from __future__ import annotations

import json
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path

from quant_system.options.pricing import SCHWAB_FEE_PER_CONTRACT


@dataclass
class OpenSpread:
    spread_id: str
    symbol: str
    expiration: str
    short_strike: float
    long_strike: float
    qty: int
    entry_credit_per_share: float
    collateral_usd: float
    entry_fee_usd: float
    opened_utc: str
    max_profit_usd: float


@dataclass
class ClosedSpread:
    spread_id: str
    symbol: str
    expiration: str
    short_strike: float
    long_strike: float
    qty: int
    entry_credit_per_share: float
    exit_debit_per_share: float
    total_fees_usd: float
    realized_pnl_usd: float
    reason: str
    opened_utc: str
    closed_utc: str


class OptionsPaperBroker:
    """严格限定风险、零融资的美股期权模拟盘账本。"""

    def __init__(self, ledger_path: Path, initial_cash_usd: float = 2000.0, fee_per_leg: float = SCHWAB_FEE_PER_CONTRACT) -> None:
        self.ledger_path = Path(ledger_path)
        self.fee_per_leg = float(fee_per_leg)
        self.initial_cash_usd = float(initial_cash_usd)
        self.free_cash_usd = float(initial_cash_usd)
        self.locked_collateral_usd = 0.0
        self.open_spreads: list[OpenSpread] = []
        self.closed_spreads: list[ClosedSpread] = []
        if self.ledger_path.exists():
            self._load()

    def _load(self) -> None:
        data = json.loads(self.ledger_path.read_text(encoding="utf-8"))
        self.initial_cash_usd = float(data["initial_cash_usd"])
        self.free_cash_usd = float(data["free_cash_usd"])
        self.locked_collateral_usd = float(data["locked_collateral_usd"])
        self.open_spreads = [OpenSpread(**r) for r in (data.get("open_spreads") or [])]
        self.closed_spreads = [ClosedSpread(**r) for r in (data.get("closed_spreads") or [])]

    def save(self) -> None:
        self.ledger_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "initial_cash_usd": round(self.initial_cash_usd, 4),
            "free_cash_usd": round(self.free_cash_usd, 4),
            "locked_collateral_usd": round(self.locked_collateral_usd, 4),
            "open_spreads": [asdict(s) for s in self.open_spreads],
            "closed_spreads": [asdict(s) for s in self.closed_spreads],
        }
        tmp = self.ledger_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.ledger_path)

    def equity_usd(self, mark_debits: dict[str, float] | None = None) -> float:
        """估算总净值 = 自由现金 + 锁定抵押金 + 持仓浮动盈亏。"""
        base = self.free_cash_usd + self.locked_collateral_usd
        if not mark_debits:
            return base
        mtm = 0.0
        for s in self.open_spreads:
            if s.spread_id in mark_debits:
                debit = float(mark_debits[s.spread_id])
                mtm += (s.entry_credit_per_share - debit) * 100.0 * s.qty
        return base + mtm

    def open_put_credit_spread(
        self,
        *,
        symbol: str,
        expiration: str,
        short_strike: float,
        long_strike: float,
        qty: int,
        net_credit_per_share: float,
        opened_utc: str | None = None,
    ) -> OpenSpread:
        """开仓限定风险看跌信用价差；严格校验零融资与非裸卖空。"""
        if qty <= 0:
            raise ValueError("qty must be positive")
        if long_strike >= short_strike:
            raise ValueError("Refused naked/invalid spread: require long_strike < short_strike")
        if net_credit_per_share <= 0:
            raise ValueError("net_credit_per_share must be positive")
        width = short_strike - long_strike
        if net_credit_per_share >= width:
            raise ValueError("net_credit cannot exceed spread width")

        collateral = (width - net_credit_per_share) * 100.0 * qty
        fee = 2.0 * self.fee_per_leg * qty
        required = collateral + fee
        if required > self.free_cash_usd + 1e-9:
            raise ValueError(
                f"Zero-margin guard refused spread: required ${required:.2f} > free_cash ${self.free_cash_usd:.2f}"
            )

        self.free_cash_usd -= required
        self.locked_collateral_usd += collateral
        spread = OpenSpread(
            spread_id=uuid.uuid4().hex[:10],
            symbol=symbol.upper(),
            expiration=expiration,
            short_strike=float(short_strike),
            long_strike=float(long_strike),
            qty=int(qty),
            entry_credit_per_share=float(net_credit_per_share),
            collateral_usd=float(collateral),
            entry_fee_usd=float(fee),
            opened_utc=opened_utc or datetime.now(timezone.utc).isoformat(timespec="seconds"),
            max_profit_usd=float(net_credit_per_share * 100.0 * qty),
        )
        self.open_spreads.append(spread)
        return spread

    def close_spread(
        self,
        spread_id: str,
        exit_debit_per_share: float,
        reason: str,
        at_expiry: bool = False,
        closed_utc: str | None = None,
    ) -> ClosedSpread:
        idx = next((i for i, s in enumerate(self.open_spreads) if s.spread_id == spread_id), None)
        if idx is None:
            raise KeyError(f"Unknown spread_id: {spread_id}")
        s = self.open_spreads.pop(idx)
        exit_fee = 0.0 if at_expiry else (2.0 * self.fee_per_leg * s.qty)
        gross_pnl = (s.entry_credit_per_share - float(exit_debit_per_share)) * 100.0 * s.qty
        net_pnl = gross_pnl - s.entry_fee_usd - exit_fee

        # Release collateral and settle net cash delta (entry_fee was already deducted on open)
        self.locked_collateral_usd = max(0.0, self.locked_collateral_usd - s.collateral_usd)
        self.free_cash_usd += s.collateral_usd + gross_pnl - exit_fee

        closed = ClosedSpread(
            spread_id=s.spread_id,
            symbol=s.symbol,
            expiration=s.expiration,
            short_strike=s.short_strike,
            long_strike=s.long_strike,
            qty=s.qty,
            entry_credit_per_share=s.entry_credit_per_share,
            exit_debit_per_share=float(exit_debit_per_share),
            total_fees_usd=s.entry_fee_usd + exit_fee,
            realized_pnl_usd=float(net_pnl),
            reason=reason,
            opened_utc=s.opened_utc,
            closed_utc=closed_utc or datetime.now(timezone.utc).isoformat(timespec="seconds"),
        )
        self.closed_spreads.append(closed)
        return closed

    def evaluate_exit_rule(
        self,
        spread: OpenSpread,
        current_debit_per_share: float,
        dte: int,
        profit_take_frac: float = 0.50,
        stop_loss_mult: float = 2.0,
        close_dte: int = 14,
    ) -> str | None:
        """检查机械退出规则：到期 / 50% 止盈 / 2x 权利金止损 / 14 DTE 平仓。"""
        if dte <= 0:
            return "expiry"
        if current_debit_per_share <= spread.entry_credit_per_share * (1.0 - profit_take_frac):
            return "profit_take_50pct"
        if current_debit_per_share >= spread.entry_credit_per_share * (1.0 + stop_loss_mult):
            return "stop_loss_2x"
        if dte <= close_dte:
            return "dte_14_close"
        return None
