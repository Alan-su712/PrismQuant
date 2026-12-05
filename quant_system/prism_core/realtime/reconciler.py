"""周期性交易所实盘持仓对账器（ExchangePositionReconciler）。

比对本地 Alpha-X FSM 账本与交易所真实持仓，精准检出幽灵仓位、孤儿未纳管仓位、多空反向或数量漂移；
严重漂移时可选自动拉闸 KILL_SWITCH（Fail-Closed 护盘）。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class PositionDrift:
    symbol: str
    drift_type: str  # GHOST_LOCAL_POSITION | ORPHAN_EXCHANGE_POSITION | SIDE_MISMATCH | QTY_DRIFT
    severity: str  # "WARNING" | "CRITICAL"
    local_side: str
    local_qty: float
    exchange_side: str
    exchange_qty: float
    detail: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class ExchangePositionReconciler:
    def __init__(
        self,
        *,
        qty_rel_tol: float = 0.02,
        engage_kill_on_critical: bool = False,
        kill_switch_path: Path | None = None,
    ) -> None:
        self.qty_rel_tol = max(0.0, float(qty_rel_tol))
        self.engage_kill_on_critical = bool(engage_kill_on_critical)
        self.kill_switch_path = kill_switch_path

    def reconcile(
        self,
        local_positions: dict[str, dict[str, Any]],
        exchange_positions: dict[str, dict[str, Any]],
    ) -> dict[str, Any]:
        loc_norm: dict[str, tuple[str, float]] = {}
        for sym, pos in (local_positions or {}).items():
            q = abs(float(pos.get("quantity") or 0.0))
            if q > 1e-12:
                loc_norm[str(sym).upper()] = (str(pos.get("side") or "").upper(), q)

        ex_norm: dict[str, tuple[str, float]] = {}
        for sym, pos in (exchange_positions or {}).items():
            q = abs(float(pos.get("quantity") or pos.get("positionAmt") or pos.get("size") or 0.0))
            if q > 1e-12:
                raw_s = str(pos.get("side") or "").upper()
                if not raw_s and pos.get("positionAmt") is not None:
                    raw_s = "LONG" if float(pos["positionAmt"]) > 0 else "SHORT"
                ex_norm[str(sym).upper()] = (raw_s or "LONG", q)

        drifts: list[PositionDrift] = []
        all_syms = sorted(set(loc_norm.keys()) | set(ex_norm.keys()))
        for sym in all_syms:
            l_rec = loc_norm.get(sym)
            e_rec = ex_norm.get(sym)
            if l_rec and not e_rec:
                drifts.append(
                    PositionDrift(
                        symbol=sym,
                        drift_type="GHOST_LOCAL_POSITION",
                        severity="CRITICAL",
                        local_side=l_rec[0],
                        local_qty=l_rec[1],
                        exchange_side="FLAT",
                        exchange_qty=0.0,
                        detail="Local ledger tracks an open position that does not exist on exchange",
                    )
                )
            elif e_rec and not l_rec:
                drifts.append(
                    PositionDrift(
                        symbol=sym,
                        drift_type="ORPHAN_EXCHANGE_POSITION",
                        severity="CRITICAL",
                        local_side="FLAT",
                        local_qty=0.0,
                        exchange_side=e_rec[0],
                        exchange_qty=e_rec[1],
                        detail="Exchange holds an unmanaged live position missing from local ledger",
                    )
                )
            elif l_rec and e_rec:
                if l_rec[0] != e_rec[0]:
                    drifts.append(
                        PositionDrift(
                            symbol=sym,
                            drift_type="SIDE_MISMATCH",
                            severity="CRITICAL",
                            local_side=l_rec[0],
                            local_qty=l_rec[1],
                            exchange_side=e_rec[0],
                            exchange_qty=e_rec[1],
                            detail=f"Direction mismatch: local={l_rec[0]} vs exchange={e_rec[0]}",
                        )
                    )
                else:
                    rel_diff = abs(l_rec[1] - e_rec[1]) / max(l_rec[1], e_rec[1], 1e-12)
                    if rel_diff > self.qty_rel_tol:
                        sev = "CRITICAL" if rel_diff > 0.25 else "WARNING"
                        drifts.append(
                            PositionDrift(
                                symbol=sym,
                                drift_type="QTY_DRIFT",
                                severity=sev,
                                local_side=l_rec[0],
                                local_qty=l_rec[1],
                                exchange_side=e_rec[0],
                                exchange_qty=e_rec[1],
                                detail=f"Quantity drift {rel_diff * 100.0:.2f}% exceeds tolerance {self.qty_rel_tol * 100.0:.2f}%",
                            )
                        )

        critical_count = sum(1 for d in drifts if d.severity == "CRITICAL")
        kill_triggered = False
        if critical_count > 0 and self.engage_kill_on_critical:
            from quant_system.engine.runner import enable_kill_switch

            enable_kill_switch(
                reason=f"Position reconciliation critical drift ({critical_count} symbols)",
                path=self.kill_switch_path,
            )
            kill_triggered = True

        return {
            "in_sync": len(drifts) == 0,
            "critical_drifts": critical_count,
            "total_drifts": len(drifts),
            "kill_switch_triggered": kill_triggered,
            "drifts": [d.to_dict() for d in drifts],
        }
