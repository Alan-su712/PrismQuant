"""独立预测市场模拟盘账本与 Brier Score 概率校准追踪引擎（物理隔离于美股与合约账本）。"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from quant_system.io_utils import atomic_write_json
from quant_system.paths import PREDICTION_PAPER_LEDGER_PATH


def _default_pred_ledger(initial_capital: float = 1000.0, now_iso: str = "") -> dict[str, Any]:
    cap = round(max(50.0, float(initial_capital)), 2)
    return {
        "schema_version": 1,
        "venue": "polymarket_paper",
        "initial_capital_usd": cap,
        "cash_usd": cap,
        "equity_usd": cap,
        "realized_pnl_usd": 0.0,
        "unrealized_pnl_usd": 0.0,
        "brier_score": None,
        "market_baseline_brier": None,
        "resolved_count": 0,
        "win_count": 0,
        "positions": [],
        "settled": [],
        "updated_utc": now_iso,
    }


def load_prediction_paper_ledger(
    path: Path | None = None,
    *,
    initial_capital: float = 1000.0,
) -> dict[str, Any]:
    target = Path(path or PREDICTION_PAPER_LEDGER_PATH)
    if not target.is_file():
        return _default_pred_ledger(initial_capital=initial_capital)
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
        if isinstance(raw, dict) and "cash_usd" in raw:
            return raw
    except Exception:  # noqa: BLE001
        pass
    return _default_pred_ledger(initial_capital=initial_capital)


class PredictionPaperLedger:
    """支持 YES/NO 二元仓位模拟、实时隐含赔率盯市与 Brier Score 长期校准统计的独立账本。"""

    def __init__(
        self,
        ledger_path: Path | None = None,
        *,
        initial_capital: float = 1000.0,
    ) -> None:
        self.path = Path(ledger_path or PREDICTION_PAPER_LEDGER_PATH)
        self.state = load_prediction_paper_ledger(self.path, initial_capital=initial_capital)

    def _recompute(self) -> None:
        positions = self.state.get("positions") or []
        pos_val = sum(float(p.get("shares") or 0.0) * float(p.get("current_prob") or p.get("entry_prob") or 0.0) for p in positions)
        cost_val = sum(float(p.get("stake_usd") or 0.0) for p in positions)
        self.state["unrealized_pnl_usd"] = round(pos_val - cost_val, 2)
        self.state["equity_usd"] = round(float(self.state.get("cash_usd") or 0.0) + pos_val, 2)

        settled = self.state.get("settled") or []
        if settled:
            brier_model = sum(float(s["model_brier"]) for s in settled) / len(settled)
            brier_mkt = sum(float(s["market_brier"]) for s in settled) / len(settled)
            self.state["brier_score"] = round(brier_model, 4)
            self.state["market_baseline_brier"] = round(brier_mkt, 4)
            self.state["resolved_count"] = len(settled)
            self.state["win_count"] = sum(1 for s in settled if float(s.get("pnl_usd") or 0.0) > 0)

    def save(self) -> None:
        self._recompute()
        atomic_write_json(self.path, self.state)

    def place_paper_bet(
        self,
        *,
        market_id: str,
        question: str,
        side: str,
        entry_prob: float,
        calibrated_prob_side: float,
        stake_usd: float,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        s = str(side or "").strip().upper()
        if s in {"BET_YES", "YES"}:
            s = "YES"
        elif s in {"BET_NO", "NO"}:
            s = "NO"
        else:
            return {"ok": False, "reason": f"非法预测方向: {side}"}

        prob = max(0.02, min(0.98, float(entry_prob)))
        stake = round(float(stake_usd), 2)
        if stake <= 0.5:
            return {"ok": False, "reason": "凯利建议下注额过低（<= $0.50），跳过建仓"}
        cash = float(self.state.get("cash_usd") or 0.0)
        if stake > cash:
            stake = round(cash, 2)
        if stake <= 0.5:
            return {"ok": False, "reason": "预测资金池可用现金不足"}

        # 禁止同一 market_id 重复叠加下注超过单事件上限
        positions = self.state.setdefault("positions", [])
        if any(str(p.get("market_id")) == str(market_id) for p in positions):
            return {"ok": False, "reason": "该事件已存在模拟持仓，避免相关性集中叠加"}

        ref_now = now or datetime.now(timezone.utc)
        ts = ref_now.astimezone(timezone.utc).isoformat(timespec="seconds")
        shares = round(stake / prob, 4)
        self.state["cash_usd"] = round(cash - stake, 2)
        rec = {
            "market_id": str(market_id),
            "question": str(question)[:160],
            "side": s,
            "entry_prob": round(prob, 4),
            "current_prob": round(prob, 4),
            "calibrated_prob_side": round(max(0.01, min(0.99, float(calibrated_prob_side))), 4),
            "stake_usd": stake,
            "shares": shares,
            "opened_utc": ts,
        }
        positions.append(rec)
        self.state["updated_utc"] = ts
        self.save()
        return {"ok": True, "position": rec, "ledger": self.state}

    def settle_market(
        self,
        *,
        market_id: str,
        outcome_yes_won: bool,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        """当事件公布官方结算结果后，结算盈亏并更新模型 vs 市场的 Brier Score 统计。"""
        positions = self.state.setdefault("positions", [])
        target_idx = next((i for i, p in enumerate(positions) if str(p.get("market_id")) == str(market_id)), None)
        if target_idx is None:
            return {"ok": False, "reason": f"未找到市场 {market_id} 的活跃预测持仓"}
        pos = positions.pop(target_idx)
        ref_now = now or datetime.now(timezone.utc)
        ts = ref_now.astimezone(timezone.utc).isoformat(timespec="seconds")

        side = str(pos["side"]).upper()
        side_won = (side == "YES" and outcome_yes_won) or (side == "NO" and not outcome_yes_won)
        y = 1.0 if side_won else 0.0
        payout = float(pos["shares"]) * y
        pnl = round(payout - float(pos["stake_usd"]), 2)

        p_model = float(pos["calibrated_prob_side"])
        p_mkt = float(pos["entry_prob"])
        model_brier = round((p_model - y) ** 2, 4)
        mkt_brier = round((p_mkt - y) ** 2, 4)

        self.state["cash_usd"] = round(float(self.state["cash_usd"]) + payout, 2)
        self.state["realized_pnl_usd"] = round(float(self.state.get("realized_pnl_usd") or 0.0) + pnl, 2)
        self.state.setdefault("settled", []).append({
            **pos,
            "outcome_won": side_won,
            "payout_usd": round(payout, 2),
            "pnl_usd": pnl,
            "model_brier": model_brier,
            "market_brier": mkt_brier,
            "settled_utc": ts,
        })
        self.state["updated_utc"] = ts
        self.save()
        return {"ok": True, "pnl_usd": pnl, "model_brier": model_brier, "market_brier": mkt_brier}
