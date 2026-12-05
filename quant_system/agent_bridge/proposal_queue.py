"""Tier-2 Human-in-the-Loop 交易提案队列（外部 AI Agent 只能提案或拉闸 KILL，绝不能直接动真钱）。"""

from __future__ import annotations

import json
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from quant_system.io_utils import atomic_write_json
from quant_system.paths import RUNTIME


def default_proposals_path() -> Path:
    return RUNTIME / "agent_proposals.json"


@dataclass
class TradeProposal:
    proposal_id: str
    created_utc: str
    actor: str
    venue: str
    symbol: str
    side: str  # "LONG" | "SHORT" | "BUY" | "SELL" | "CLOSE"
    notional_usd: float
    stop_price: float | None
    take_profit_price: float | None
    rationale: str
    status: str = "PENDING_HUMAN_APPROVAL"  # PENDING_HUMAN_APPROVAL | APPROVED | REJECTED | EXPIRED
    reviewed_by: str = ""
    reviewed_utc: str = ""
    review_note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class ProposalQueue:
    """持久化待人工审批的实盘交易提案队列。"""

    def __init__(self, path: Path | None = None) -> None:
        self.path = Path(path) if path is not None else default_proposals_path()

    def _load_all(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            return list(raw) if isinstance(raw, list) else []
        except Exception:  # noqa: BLE001
            return []

    def _save_all(self, rows: list[dict[str, Any]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_json(self.path, rows[-200:])

    def create(
        self,
        *,
        actor: str,
        venue: str,
        symbol: str,
        side: str,
        notional_usd: float,
        rationale: str,
        stop_price: float | None = None,
        take_profit_price: float | None = None,
    ) -> dict[str, Any]:
        clean_side = str(side or "").strip().upper()
        if clean_side not in {"LONG", "SHORT", "BUY", "SELL", "CLOSE"}:
            raise ValueError(f"Unsupported side: {side}")
        notional = float(notional_usd)
        if notional <= 0.0:
            raise ValueError("notional_usd must be positive")
        prop = TradeProposal(
            proposal_id=f"prop-{uuid.uuid4().hex[:10]}",
            created_utc=datetime.now(timezone.utc).isoformat(),
            actor=str(actor or "agent:unknown")[:64],
            venue=str(venue or "binance").strip().lower(),
            symbol=str(symbol or "").strip().upper(),
            side=clean_side,
            notional_usd=round(notional, 2),
            stop_price=round(float(stop_price), 6) if stop_price is not None else None,
            take_profit_price=round(float(take_profit_price), 6) if take_profit_price is not None else None,
            rationale=str(rationale or "").strip()[:500],
        )
        rows = self._load_all()
        rec = prop.to_dict()
        rows.append(rec)
        self._save_all(rows)
        return rec

    def list(self, *, status: str | None = None) -> list[dict[str, Any]]:
        rows = self._load_all()
        if not status:
            return rows
        want = str(status).strip().upper()
        return [r for r in rows if str(r.get("status", "")).upper() == want]

    def decide(self, proposal_id: str, *, approve: bool, reviewer: str = "human", note: str = "") -> dict[str, Any]:
        rows = self._load_all()
        for r in rows:
            if r.get("proposal_id") == proposal_id:
                r["status"] = "APPROVED" if approve else "REJECTED"
                r["reviewed_by"] = str(reviewer or "human")[:64]
                r["reviewed_utc"] = datetime.now(timezone.utc).isoformat()
                r["review_note"] = str(note or "")[:300]
                self._save_all(rows)
                return r
        raise KeyError(f"Proposal not found: {proposal_id}")
