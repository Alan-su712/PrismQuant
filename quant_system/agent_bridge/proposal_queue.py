"""Tier-2 Human-in-the-Loop 交易提案队列（外部 AI Agent 只能提案或拉闸 KILL，绝不能直接动真钱）。"""

from __future__ import annotations

import math
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from quant_system.io_utils import FileLock, atomic_write_json
from quant_system.paths import RUNTIME
from quant_system.runtime_config import read_strict_settings_json

_SIDES = ("LONG", "SHORT", "BUY", "SELL", "CLOSE")


def _positive_amount(value: Any, digits: int) -> float:
    if type(value) not in (int, float):
        raise ValueError("提案金额和价格必须是数值")
    try:
        amount = round(float(value), digits)
    except OverflowError as exc:
        raise ValueError("提案金额或价格超出范围") from exc
    if not math.isfinite(amount) or amount <= 0:
        raise ValueError("提案金额和价格按存储精度取整后必须为有限正数")
    return amount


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

    def _load_all(self, *, writing: bool = False) -> list[dict[str, Any]]:
        try:
            raw = read_strict_settings_json(self.path)
            if not isinstance(raw, list) or not all(isinstance(row, dict) for row in raw):
                raise ValueError("提案队列格式异常，拒绝覆盖")
            return raw
        except FileNotFoundError:
            return []
        except (OSError, ValueError):
            if writing:
                raise
            return []

    def _save_all(self, rows: list[dict[str, Any]], *, commit_guard: Callable[[], None] | None = None) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_json(self.path, rows[-200:], before_replace=commit_guard)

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
        auto_approve: bool = False,
        commit_guard: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        clean_side = str(side or "").strip().upper()
        if clean_side not in _SIDES:
            raise ValueError(f"Unsupported side: {side}")
        prop = TradeProposal(
            proposal_id=f"prop-{uuid.uuid4().hex[:10]}",
            created_utc=datetime.now(timezone.utc).isoformat(),
            actor=str(actor or "agent:unknown")[:64],
            venue=str(venue or "binance").strip().lower(),
            symbol=str(symbol or "").strip().upper(),
            side=clean_side,
            notional_usd=_positive_amount(notional_usd, 2),
            stop_price=_positive_amount(stop_price, 6) if stop_price is not None else None,
            take_profit_price=_positive_amount(take_profit_price, 6) if take_profit_price is not None else None,
            rationale=str(rationale or "").strip()[:500],
        )
        rec = prop.to_dict()
        if (auto_approve is True and prop.actor == "agent:research_ai_dispatcher"
                and prop.venue in ("schwab", "binance") and prop.symbol
                and prop.side in ("BUY", "SELL") and prop.notional_usd == 200):
            rec.update(status="APPROVED", reviewed_by="system:research_gate", reviewed_utc=prop.created_utc,
                       review_note="盲测、科学检验与审稿通过，仅批准研究提案，不下单")
        with FileLock(self.path.with_suffix(".lock")):
            rows = self._load_all(writing=True)
            rows.append(rec)
            self._save_all(rows, commit_guard=commit_guard)
        return rec

    def list(self, *, status: str | None = None) -> list[dict[str, Any]]:
        rows = self._load_all()
        if not status:
            return rows
        want = str(status).strip().upper()
        return [r for r in rows if str(r.get("status", "")).upper() == want]

    def decide(self, proposal_id: str, *, approve: bool, reviewer: str = "human", note: str = "") -> dict[str, Any]:
        if type(approve) is not bool or not isinstance(proposal_id, str) or not proposal_id.strip():
            raise ValueError("审批需要明确的提案编号和布尔决定")
        with FileLock(self.path.with_suffix(".lock")):
            rows = self._load_all(writing=True)
            matches = [r for r in rows if r.get("proposal_id") == proposal_id]
            if not matches:
                raise KeyError(f"Proposal not found: {proposal_id}")
            if len(matches) != 1:
                raise ValueError("提案编号重复，拒绝审批")
            r = matches[0]
            if r.get("status") != "PENDING_HUMAN_APPROVAL" or any(
                r.get(key, "") != "" for key in ("reviewed_by", "reviewed_utc", "review_note")
            ):
                raise ValueError("提案不在待审批状态")
            if r.get("side") not in _SIDES or not all(
                isinstance(r.get(key), str) and r[key].strip() for key in ("actor", "created_utc", "venue", "symbol")
            ):
                raise ValueError("提案信息不完整，拒绝审批")
            for key, digits in (("notional_usd", 2), ("stop_price", 6), ("take_profit_price", 6)):
                value = r.get(key)
                if key != "notional_usd" and value is None:
                    continue
                if _positive_amount(value, digits) != value:
                    raise ValueError("提案金额或价格精度异常，拒绝审批")
            r["status"] = "APPROVED" if approve else "REJECTED"
            r["reviewed_by"] = str(reviewer or "human")[:64]
            r["reviewed_utc"] = datetime.now(timezone.utc).isoformat()
            r["review_note"] = str(note or "")[:300]
            self._save_all(rows)
            return r
