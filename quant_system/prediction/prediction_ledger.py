"""独立预测市场模拟盘账本与 Brier Score 概率校准追踪引擎（物理隔离于美股与合约账本）。"""

from __future__ import annotations

import math
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from quant_system.io_utils import FileLock, atomic_write_json, safe_read_json
from quant_system.paths import PREDICTION_ARCHIVE_DIR, PREDICTION_PAPER_LEDGER_PATH

# re-exports restored after lint autofix


def _parse_iso_utc(raw: str | None) -> datetime | None:
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


_UNDERLYING_PATTERNS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("BTC", ("BITCOIN", "BTC")),
    ("ETH", ("ETHEREUM", "ETH")),
    ("SOL", ("SOLANA", "SOL")),
    ("XRP", ("RIPPLE", "XRP")),
    ("DOGE", ("DOGECOIN", "DOGE")),
    ("BNB", ("BINANCE COIN", "BNB")),
    ("AVAX", ("AVALANCHE", "AVAX")),
    ("SUI", ("SUI",)),
)


def infer_underlying_symbol(question: str = "", explicit: str = "") -> str:
    """统一提取预测市场底层加密标的符号（显式字段优先，缺失时从题干精确匹配）。"""
    sym = str(explicit or "").strip().upper()
    if sym:
        return sym
    q = str(question or "").upper()
    if not q:
        return ""
    for code, kws in _UNDERLYING_PATTERNS:
        for kw in kws:
            if len(kw) <= 3:
                if re.search(rf"(?<![A-Z0-9]){re.escape(kw)}(?![A-Z0-9])", q):
                    return code
            elif kw in q:
                return code
    return ""


def expiry_week_bucket(end_date: str | None) -> str:
    """将事件到期时间归一化为 ISO 周桶 (YYYY-Www)，用于跨支柱相关性聚簇核算。"""
    dt = _parse_iso_utc(end_date)
    if dt is None:
        return "UNKNOWN"
    iso = dt.isocalendar()
    return f"{iso.year}-W{iso.week:02d}"


def check_correlated_exposure_cap(
    positions: list[dict[str, Any]],
    *,
    underlying_symbol: str,
    end_date: str | None,
    side: str,
    stake_usd: float,
    initial_capital: float = 1000.0,
    max_symbol_pct: float = 0.06,
    min_stake_usd: float = 2.0,
) -> dict[str, Any]:
    """跨支柱（Deribit + PrismMind 等）统一相关性风险预算封顶。

    规则：
    1. 同一 (underlying_symbol, expiry_week_bucket, side) 全系统最多持有 1 笔主仓，
       彻底防止多套策略在同一周对同一币种隐性叠加多倍方向敞口；
    2. 同一 underlying_symbol 跨全部支柱总在途本金 <= max(25, initial_capital * max_symbol_pct)，
       超额时自动缩放至剩余预算，不足 min_stake_usd 则拒单。
    """
    sym = str(underlying_symbol or "").strip().upper()
    sd = str(side or "").strip().upper()
    req_stake = round(max(0.0, float(stake_usd or 0.0)), 2)
    if not sym:
        return {"ok": req_stake >= min_stake_usd, "adjusted_stake_usd": req_stake, "reason": "NO_UNDERLYING"}

    wk = expiry_week_bucket(end_date)
    used_sym_usd = 0.0
    for p in positions or []:
        p_sym = infer_underlying_symbol(str(p.get("question") or ""), str(p.get("underlying_symbol") or ""))
        if p_sym != sym:
            continue
        used_sym_usd += max(0.0, float(p.get("stake_usd") or 0.0))
        p_side = str(p.get("side") or "").strip().upper()
        p_wk = expiry_week_bucket(p.get("end_date"))
        if p_side == sd and (wk == p_wk or wk == "UNKNOWN" or p_wk == "UNKNOWN"):
            return {
                "ok": False,
                "adjusted_stake_usd": 0.0,
                "reason": f"CORRELATED_WEEK_SIDE_CAP:{sym}:{wk}:{sd}",
                "used_symbol_usd": round(used_sym_usd, 2),
            }

    cap_usd = max(25.0, round(max(50.0, float(initial_capital or 1000.0)) * float(max_symbol_pct), 2))
    rem_usd = round(max(0.0, cap_usd - used_sym_usd), 2)
    if rem_usd < float(min_stake_usd):
        return {
            "ok": False,
            "adjusted_stake_usd": 0.0,
            "reason": f"CORRELATED_SYMBOL_NOTIONAL_CAP:{sym}({used_sym_usd:.2f}/{cap_usd:.2f})",
            "used_symbol_usd": round(used_sym_usd, 2),
            "cap_symbol_usd": cap_usd,
        }
    adj = round(min(req_stake, rem_usd), 2)
    return {
        "ok": adj >= float(min_stake_usd),
        "adjusted_stake_usd": adj,
        "reason": "OK" if adj >= req_stake else "SCALED_TO_SYMBOL_CAP",
        "used_symbol_usd": round(used_sym_usd, 2),
        "cap_symbol_usd": cap_usd,
    }


DIRECTIONAL_PILLARS: frozenset[str] = frozenset({
    "DERIBIT_SURFACE",
    "PRISM_MIND_AUTO",
    "LEGACY_5M",
    "LEGACY_DIRECTIONAL",
    "MANUAL_EVENT",
})
NON_DIRECTIONAL_PILLARS: frozenset[str] = frozenset({
    "COMBO_ARB",
    "TAIL_CARRY",
    "SLOW_LP_MAKER",
})


def infer_record_pillar(rec: dict[str, Any] | None) -> str:
    """统一推导预测模拟记录的归属支柱；保证历史无标签记录无损回填且非方向性记录与 Brier 分母隔离。"""
    if not isinstance(rec, dict):
        return "LEGACY_DIRECTIONAL"
    raw = str(rec.get("strategy_pillar") or "").strip().upper()
    if raw and raw != "LEGACY_UNKNOWN":
        if raw == "MANUAL":
            return "MANUAL_EVENT"
        return raw
    if bool(rec.get("is_crypto_short")):
        return "LEGACY_5M"
    if rec.get("payoff_type") or rec.get("deribit_iv_pct") is not None:
        return "DERIBIT_SURFACE"
    em = str(rec.get("entry_mode") or "").strip().upper()
    if em in DIRECTIONAL_PILLARS or em in NON_DIRECTIONAL_PILLARS:
        return em
    if em == "MANUAL":
        return "MANUAL_EVENT"
    return "LEGACY_DIRECTIONAL"


def backfill_ledger_pillars(state: dict[str, Any] | None) -> dict[str, Any]:
    """就地为 positions / settled 补齐缺失的 strategy_pillar 字段。"""
    if not isinstance(state, dict):
        return {}
    for bucket_k in ("positions", "settled"):
        rows = state.get(bucket_k)
        if not isinstance(rows, list):
            continue
        for item in rows:
            if isinstance(item, dict):
                cur_p = str(item.get("strategy_pillar") or "").strip().upper()
                if (not cur_p) or cur_p == "LEGACY_UNKNOWN":
                    item["strategy_pillar"] = infer_record_pillar(item)
    return state


def _default_pred_ledger(initial_capital: float = 1000.0, now_iso: str = "") -> dict[str, Any]:
    cap = round(max(50.0, float(initial_capital)), 2)
    return {
        "schema_version": 2,
        "venue": "polymarket_paper",
        "initial_capital_usd": cap,
        "cash_usd": cap,
        "equity_usd": cap,
        "realized_pnl_usd": 0.0,
        "unrealized_pnl_usd": 0.0,
        "brier_score": None,
        "market_baseline_brier": None,
        "resolved_count": 0,
        "brier_resolved_count": 0,
        "win_count": 0,
        "positions": [],
        "settled": [],
        "arb_baskets": [],
        "settled_arb_baskets": [],
        "shadow_5m_open": [],
        "shadow_5m_settled": [],
        "updated_utc": now_iso,
    }


def load_prediction_paper_ledger(
    path: Path | None = None,
    *,
    initial_capital: float = 1000.0,
) -> dict[str, Any]:
    target = Path(path or PREDICTION_PAPER_LEDGER_PATH)
    raw = safe_read_json(target, default=None, backup_corrupt=True)
    if isinstance(raw, dict) and "cash_usd" in raw:
        return backfill_ledger_pillars(raw)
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
        backfill_ledger_pillars(self.state)
        positions = self.state.get("positions") or []
        pos_val = 0.0
        cost_val = 0.0
        for p in positions:
            sh = float(p.get("shares") or 0.0)
            cur_p = float(p.get("current_prob") or p.get("entry_prob") or 0.0)
            stk = float(p.get("stake_usd") or 0.0)
            mkt_val = sh * cur_p
            p["unrealized_pnl_usd"] = round(mkt_val - stk, 2)
            p["unrealized_return_pct"] = round(((mkt_val - stk) / stk) * 100.0, 2) if stk > 0 else 0.0
            pos_val += mkt_val
            cost_val += stk
        baskets = self.state.get("arb_baskets") or []
        basket_val = sum(float(b.get("cost_usd") or 0.0) for b in baskets if str(b.get("status") or "OPEN") == "OPEN")
        self.state["unrealized_pnl_usd"] = round(pos_val - cost_val, 2)
        self.state["equity_usd"] = round(float(self.state.get("cash_usd") or 0.0) + pos_val + basket_val, 2)

        settled = self.state.get("settled") or []
        settled_baskets = self.state.get("settled_arb_baskets") or []
        self.state["directional_realized_pnl_usd"] = round(
            sum(
                float(s.get("pnl_usd") or 0.0)
                for s in settled
                if infer_record_pillar(s) in DIRECTIONAL_PILLARS
            ),
            2,
        )
        self.state["tail_carry_realized_pnl_usd"] = round(
            sum(
                float(s.get("pnl_usd") or 0.0)
                for s in settled
                if infer_record_pillar(s) == "TAIL_CARRY"
            ),
            2,
        )
        self.state["arb_realized_pnl_usd"] = round(
            sum(float(b.get("pnl_usd") or 0.0) for b in settled_baskets), 2
        )
        if settled:
            brier_rows = [
                s for s in settled
                if infer_record_pillar(s) in DIRECTIONAL_PILLARS
                and s.get("model_brier") is not None
                and s.get("market_brier") is not None
            ]
            if brier_rows:
                brier_model = sum(float(s["model_brier"]) for s in brier_rows) / len(brier_rows)
                brier_mkt = sum(float(s["market_brier"]) for s in brier_rows) / len(brier_rows)
                self.state["brier_score"] = round(brier_model, 4)
                self.state["market_baseline_brier"] = round(brier_mkt, 4)
            else:
                self.state["brier_score"] = None
                self.state["market_baseline_brier"] = None
            self.state["brier_resolved_count"] = len(brier_rows)
            self.state["early_exit_count"] = sum(
                1 for s in settled if str(s.get("settlement_type") or "") == "EARLY_EXIT"
            )
            self.state["resolved_count"] = len(settled)
            self.state["win_count"] = sum(1 for s in settled if float(s.get("pnl_usd") or 0.0) > 0)

    def save(self) -> None:
        self._recompute()
        atomic_write_json(self.path, self.state)

    def reset(self, *, initial_capital: float | None = None, now: datetime | None = None) -> dict[str, Any]:
        """将预测模拟账本重置为纯净起始状态（清空活跃持仓、历史结算、套利篮子与旧 Brier 统计）。"""
        cap = round(max(20.0, min(1_000_000.0, float(initial_capital or self.initial_capital or 1000.0))), 2)
        self.initial_capital = cap
        ref_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat(timespec="seconds")
        self.state = _default_pred_ledger(cap, ref_now)
        self.save()
        return self.state

    def archive_and_reset(
        self,
        *,
        archive_dir: Path | None = None,
        initial_capital: float | None = None,
        tag: str = "cohort_backup",
        now: datetime | None = None,
    ) -> dict[str, Any]:
        """原子归档备份现有预测账本至 archive 目录，并重置为纯净起始账本开启全新前向样本队列。"""
        ref_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        ts = ref_now.isoformat(timespec="seconds")
        ts_file = ref_now.strftime("%Y%m%d_%H%M%S")
        safe_tag = "".join(ch if (ch.isalnum() or ch in {"_", "-"}) else "_" for ch in str(tag or "backup")).strip("_") or "backup"

        with FileLock(self.path.with_suffix(".lock")):
            fallback_cap = float((self.state or {}).get("initial_capital_usd") or 1000.0)
            current = load_prediction_paper_ledger(self.path, initial_capital=fallback_cap)
            if archive_dir is not None:
                arch_dir = Path(archive_dir)
            elif self.path.resolve() == PREDICTION_PAPER_LEDGER_PATH.resolve():
                arch_dir = PREDICTION_ARCHIVE_DIR
            else:
                arch_dir = self.path.parent / "archive"
            arch_dir.mkdir(parents=True, exist_ok=True)
            backup_path = arch_dir / f"prediction_paper_ledger_{safe_tag}_{ts_file}.json"
            atomic_write_json(backup_path, current)

            cap = round(max(20.0, min(1_000_000.0, float(initial_capital or current.get("initial_capital_usd") or fallback_cap))), 2)
            self.state = _default_pred_ledger(cap, ts)
            self.save()
            return {
                "ok": True,
                "archive_path": str(backup_path),
                "archived_settled_count": len(current.get("settled") or []),
                "archived_arb_baskets_count": len(current.get("arb_baskets") or []),
                "archived_equity_usd": float(current.get("equity_usd") or cap),
                "initial_capital_usd": cap,
            }

    def place_paper_bet(
        self,
        *,
        market_id: str,
        question: str,
        side: str,
        entry_prob: float,
        calibrated_prob_side: float,
        stake_usd: float,
        extra_meta: dict[str, Any] | None = None,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        s = str(side or "").strip().upper()
        if s in {"BET_YES", "YES"}:
            s = "YES"
        elif s in {"BET_NO", "NO"}:
            s = "NO"
        else:
            return {"ok": False, "reason": f"非法预测方向: {side}"}

        raw_prob = float(entry_prob)
        raw_stake = float(stake_usd)
        raw_cal = float(calibrated_prob_side)
        if not (math.isfinite(raw_prob) and math.isfinite(raw_stake) and math.isfinite(raw_cal)):
            return {"ok": False, "reason": "下注金额与概率参数必须为有限实数"}

        with FileLock(self.path.with_suffix(".lock")):
            self.state = load_prediction_paper_ledger(self.path)
            prob = max(0.02, min(0.98, raw_prob))
            stake = round(raw_stake, 2)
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
                "calibrated_prob_side": round(max(0.01, min(0.99, raw_cal)), 4),
                "raw_model_prob_side": round(max(0.01, min(0.99, raw_cal)), 4),
                "mid_market_prob_side": round(prob, 4),
                "stake_usd": stake,
                "shares": shares,
                "opened_utc": ts,
            }
            if isinstance(extra_meta, dict):
                for prob_k in ("raw_model_prob_side", "mid_market_prob_side"):
                    if prob_k in extra_meta and extra_meta[prob_k] is not None:
                        try:
                            pv = float(extra_meta[prob_k])
                            if math.isfinite(pv) and 0.01 <= pv <= 0.99:
                                rec[prob_k] = round(pv, 4)
                        except (TypeError, ValueError):
                            pass
                for mk_k in (
                    "is_crypto_short",
                    "event_start_utc",
                    "end_date",
                    "underlying_symbol",
                    "outcome_yes",
                    "outcome_no",
                    "venue",
                    "short_interval_sec",
                    "clob_token_yes",
                    "clob_token_no",
                    "clob_token_id",
                    "book_source",
                    "entry_slippage_bps",
                    "entry_mode",
                    "strategy_pillar",
                    "payoff_type",
                    "deribit_iv_pct",
                    "vrp_ratio",
                    "resolution_source",
                    "expiry_days",
                    "shadow_hedge",
                    "rule_risk_tier",
                    "net_apy_pct",
                    "excess_apy_pct",
                    "settlement_basis_risk",
                    "dispute_haircut_prob",
                ):
                    if mk_k in extra_meta and extra_meta[mk_k] is not None:
                        rec[mk_k] = extra_meta[mk_k]
            if not str(rec.get("strategy_pillar") or "").strip():
                rec["strategy_pillar"] = infer_record_pillar(rec)
            positions.append(rec)
            self.state["updated_utc"] = ts
            self.save()
            return {"ok": True, "position": rec, "ledger": self.state}

    def mark_positions_to_market(
        self,
        quote_map: dict[str, dict[str, Any]],
        *,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        """按实时 CLOB 买一卖价（或盘口最新隐含赔率）刷新活跃持仓浮盈亏。"""
        if not quote_map:
            return self.state
        with FileLock(self.path.with_suffix(".lock")):
            self.state = load_prediction_paper_ledger(self.path)
            positions = self.state.get("positions") or []
            changed = False
            for pos in positions:
                mid = str(pos.get("market_id") or "")
                q = quote_map.get(mid)
                if not isinstance(q, dict):
                    continue
                side = str(pos.get("side") or "YES").upper()
                new_p = q.get("exit_prob_yes" if side == "YES" else "exit_prob_no")
                if new_p is None:
                    new_p = q.get("current_prob")
                if new_p is not None:
                    try:
                        val = float(new_p)
                        if math.isfinite(val) and 0.01 <= val <= 0.99:
                            pos["current_prob"] = round(val, 4)
                            changed = True
                    except (TypeError, ValueError):
                        pass
                if q.get("book_source"):
                    pos["mtm_book_source"] = str(q["book_source"])
                if q.get("seconds_to_expiry") is not None:
                    pos["seconds_to_expiry"] = int(q["seconds_to_expiry"])
                if q.get("calibrated_prob_yes") is not None:
                    cy = float(q["calibrated_prob_yes"])
                    pos["live_model_prob_side"] = round(cy if side == "YES" else (1.0 - cy), 4)
            if changed:
                ref_now = now or datetime.now(timezone.utc)
                self.state["updated_utc"] = ref_now.astimezone(timezone.utc).isoformat(timespec="seconds")
                self.save()
            return self.state

    def close_position_early(
        self,
        *,
        market_id: str,
        exit_prob: float,
        reason: str = "MANUAL_EARLY_EXIT",
        exit_slippage_bps: float = 0.0,
        book_source: str = "CLOB_L2",
        now: datetime | None = None,
    ) -> dict[str, Any]:
        """盘中按 CLOB 实时买一成交价主动提前平仓兑现（不污染标准到期 Brier 统计）。"""
        raw_exit = float(exit_prob)
        if not (math.isfinite(raw_exit) and 0.01 <= raw_exit <= 0.99):
            return {"ok": False, "reason": f"非法平仓成交价: {exit_prob}"}

        with FileLock(self.path.with_suffix(".lock")):
            self.state = load_prediction_paper_ledger(self.path)
            positions = self.state.setdefault("positions", [])
            target_idx = next((i for i, p in enumerate(positions) if str(p.get("market_id")) == str(market_id)), None)
            if target_idx is None:
                return {"ok": False, "reason": f"未找到市场 {market_id} 的活跃预测持仓"}
            pos = positions.pop(target_idx)
            ref_now = now or datetime.now(timezone.utc)
            ts = ref_now.astimezone(timezone.utc).isoformat(timespec="seconds")

            ex_p = round(raw_exit, 4)
            shares = float(pos.get("shares") or 0.0)
            stake = float(pos.get("stake_usd") or 0.0)
            proceeds = round(shares * ex_p, 2)
            pnl = round(proceeds - stake, 2)

            self.state["cash_usd"] = round(float(self.state["cash_usd"]) + proceeds, 2)
            self.state["realized_pnl_usd"] = round(float(self.state.get("realized_pnl_usd") or 0.0) + pnl, 2)
            closed_rec = {
                **pos,
                "settlement_type": "EARLY_EXIT",
                "exit_reason": str(reason or "MANUAL_EARLY_EXIT"),
                "exit_prob": ex_p,
                "exit_slippage_bps": round(float(exit_slippage_bps or 0.0), 1),
                "exit_book_source": str(book_source or "CLOB_L2"),
                "outcome_won": bool(pnl > 0),
                "payout_usd": proceeds,
                "pnl_usd": pnl,
                "model_brier": None,
                "market_brier": None,
                "settled_utc": ts,
            }
            self.state.setdefault("settled", []).append(closed_rec)
            self.state["updated_utc"] = ts
            self.save()
            return {"ok": True, "pnl_usd": pnl, "proceeds_usd": proceeds, "exit_prob": ex_p, "closed": closed_rec, "ledger": self.state}

    def backfill_early_exit_brier(
        self,
        *,
        market_id: str,
        outcome_yes_won: bool,
        settled_utc: str = "",
        now: datetime | None = None,
    ) -> dict[str, Any]:
        """盘中提前平仓单在对应 5m/15m 窗口正式到期后，按真实到期胜负事后回填标准 Brier 分（不改变已落袋盈亏）。"""
        with FileLock(self.path.with_suffix(".lock")):
            self.state = load_prediction_paper_ledger(self.path)
            settled = self.state.setdefault("settled", [])
            target: dict[str, Any] | None = None
            for rec in settled:
                if str(rec.get("market_id") or "") != str(market_id):
                    continue
                if str(rec.get("settlement_type") or "") != "EARLY_EXIT":
                    continue
                if rec.get("model_brier") is not None and rec.get("market_brier") is not None:
                    continue
                if settled_utc and str(rec.get("settled_utc") or "") != str(settled_utc):
                    continue
                target = rec
                break
            if target is None:
                return {"ok": False, "reason": f"未找到待回填 Brier 的提前平仓记录: {market_id}"}

            side = str(target.get("side") or "YES").upper()
            side_won = (side == "YES" and outcome_yes_won) or (side == "NO" and not outcome_yes_won)
            y = 1.0 if side_won else 0.0
            p_model = float(target.get("calibrated_prob_side") or 0.5)
            p_mid = float(target.get("mid_market_prob_side") or target.get("entry_prob") or 0.5)
            p_entry = float(target.get("entry_prob") or 0.5)
            model_brier = round((p_model - y) ** 2, 4)
            mkt_brier = round((p_mid - y) ** 2, 4)
            entry_cost_brier = round((p_entry - y) ** 2, 4)

            ref_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
            ts = ref_now.isoformat(timespec="seconds")
            end_dt = _parse_iso_utc(target.get("end_date"))
            avail_dt = max(end_dt + timedelta(seconds=12), ref_now) if end_dt is not None else ref_now
            target["model_brier"] = model_brier
            target["market_brier"] = mkt_brier
            target["entry_cost_brier"] = entry_cost_brier
            target["expiry_outcome_won"] = bool(side_won)
            target["brier_backfilled_utc"] = ts
            target["brier_available_utc"] = avail_dt.isoformat(timespec="seconds")
            self.state["updated_utc"] = ts
            self.save()
            return {
                "ok": True,
                "market_id": str(market_id),
                "expiry_outcome_won": bool(side_won),
                "model_brier": model_brier,
                "market_brier": mkt_brier,
                "entry_cost_brier": entry_cost_brier,
            }

    def place_paper_arb_basket(
        self,
        *,
        arb_id: str,
        arb_type: str,
        title: str,
        legs: list[dict[str, Any]],
        bundle_units: float,
        guaranteed_payout_per_unit: float,
        end_date: str = "",
        now: datetime | None = None,
        leg_slippage_bps: float = 0.0,
        extra_leg_penalty_bps: float = 0.0,
        min_seconds_to_expiry: float = 600.0,
        reject_previously_settled: bool = True,
    ) -> dict[str, Any]:
        """原子写入多腿组合结构性套利篮子（所有腿同进同退，绝不单腿裸奔；含过期与已结算去重防护）。"""
        if not arb_id or not isinstance(legs, list) or len(legs) < 2:
            return {"ok": False, "reason": "套利篮子至少需包含 2 条有效对冲腿"}
        units = float(bundle_units)
        payout_u = float(guaranteed_payout_per_unit)
        if not (math.isfinite(units) and units > 0.0 and math.isfinite(payout_u) and payout_u > 0.0):
            return {"ok": False, "reason": "套利份额与保底兑付参数无效"}

        ref_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        slip_mult = 1.0 + max(0.0, float(leg_slippage_bps)) / 10000.0
        extra_legs = max(0, len(legs) - 3)
        legging_buffer_per_unit = extra_legs * (max(0.0, float(extra_leg_penalty_bps)) / 10000.0)

        norm_legs: list[dict[str, Any]] = []
        cost_per_unit = 0.0
        leg_end_dts: list[tuple[datetime, str]] = []
        for lg_item in legs:
            px = float(lg_item.get("ask_price") or 0.0)
            if not (math.isfinite(px) and 0.005 <= px <= 0.995):
                return {"ok": False, "reason": f"存在异常腿价格: {px}，原子回滚整篮建仓"}
            eff_px = min(0.995, px * slip_mult)
            cost_per_unit += eff_px
            leg_end = str(lg_item.get("end_date") or "").strip()
            leg_dt = _parse_iso_utc(leg_end)
            if leg_dt is not None:
                leg_end_dts.append((leg_dt, leg_end))
            norm_legs.append({
                "market_id": str(lg_item.get("market_id") or ""),
                "label": str(lg_item.get("label") or "")[:120],
                "side": str(lg_item.get("side") or "YES").upper(),
                "ask_price": round(eff_px, 4),
                "raw_ask_price": round(px, 4),
                "shares": round(units, 4),
                "leg_cost_usd": round(units * eff_px, 2),
                "book_source": str(lg_item.get("book_source") or "CLOB_L2"),
                **({"end_date": leg_end} if leg_end else {}),
            })

        cost_per_unit += legging_buffer_per_unit
        resolved_end_date = str(end_date or "").strip()
        resolved_end_dt = _parse_iso_utc(resolved_end_date)
        if resolved_end_dt is None and leg_end_dts:
            leg_end_dts.sort(key=lambda item: item[0])
            resolved_end_dt, resolved_end_date = leg_end_dts[-1]
        # 过期 / 临近到期硬拦截：绝不允许对已过期事件循环建仓刷模拟套利利润
        if resolved_end_dt is not None and (resolved_end_dt - ref_now).total_seconds() < float(min_seconds_to_expiry):
            return {"ok": False, "reason": "套利事件已过期或距离到期不足安全窗口，拒绝建仓"}
        if leg_end_dts and min(dt for dt, _ in leg_end_dts) < ref_now:
            return {"ok": False, "reason": "套利篮子存在已过期子腿，拒绝建仓"}

        total_cost = round(units * cost_per_unit, 2)
        min_payout = round(units * payout_u, 2)
        locked_profit = round(min_payout - total_cost, 2)
        if total_cost < 1.0:
            return {"ok": False, "reason": "套利篮子总本金过小 (< $1.00)"}
        if (leg_slippage_bps > 0.0 or extra_leg_penalty_bps > 0.0) and locked_profit <= 0.0:
            return {"ok": False, "reason": "扣除多腿并发滑点与跛腿摩擦后已无正锁利，拒绝建仓"}

        with FileLock(self.path.with_suffix(".lock")):
            self.state = load_prediction_paper_ledger(self.path)
            baskets = self.state.setdefault("arb_baskets", [])
            if any(str(b.get("arb_id")) == str(arb_id) and str(b.get("status") or "OPEN") == "OPEN" for b in baskets):
                return {"ok": False, "reason": "该组合套利篮子已持仓，避免重复叠加"}
            if reject_previously_settled and any(
                str(b.get("arb_id")) == str(arb_id) for b in (self.state.get("settled_arb_baskets") or [])
            ):
                return {"ok": False, "reason": "该套利事件历史上已结算，拒绝重复刷单"}
            cash = float(self.state.get("cash_usd") or 0.0)
            if total_cost > cash:
                # 按可用现金等比例缩放套利份额（保持多腿完全对称配比）
                scale = (cash * 0.995) / total_cost
                if scale <= 0.05:
                    return {"ok": False, "reason": "预测资金池可用现金不足以覆盖多腿套利篮子"}
                units = round(units * scale, 4)
                for nl in norm_legs:
                    nl["shares"] = units
                    nl["leg_cost_usd"] = round(units * float(nl["ask_price"]), 2)
                total_cost = round(units * cost_per_unit, 2)
                min_payout = round(units * payout_u, 2)
                locked_profit = round(min_payout - total_cost, 2)

            ts = ref_now.isoformat(timespec="seconds")
            self.state["cash_usd"] = round(cash - total_cost, 2)
            rec = {
                "arb_id": str(arb_id),
                "arb_type": str(arb_type),
                "title": str(title)[:160],
                "status": "OPEN",
                "bundle_units": round(units, 4),
                "cost_per_unit": round(cost_per_unit, 4),
                "guaranteed_payout_per_unit": round(payout_u, 4),
                "cost_usd": total_cost,
                "min_payout_usd": min_payout,
                "locked_profit_usd": locked_profit,
                "guaranteed_roi_pct": round((locked_profit / max(total_cost, 1e-6)) * 100.0, 2),
                "leg_slippage_bps": round(float(leg_slippage_bps), 1),
                "legs": norm_legs,
                "opened_utc": ts,
                **({"end_date": resolved_end_date} if resolved_end_date else {}),
            }
            baskets.append(rec)
            self.state["updated_utc"] = ts
            self.save()
            return {"ok": True, "basket": rec, "ledger": self.state}

    def settle_expired_arb_baskets(self, *, now: datetime | None = None) -> list[dict[str, Any]]:
        """到期自动按保底兑付额结算多腿套利篮子，及时释放现金回流资金池，防止模拟现金永久锁死。"""
        ref_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        ts = ref_now.isoformat(timespec="seconds")
        settled_out: list[dict[str, Any]] = []
        with FileLock(self.path.with_suffix(".lock")):
            self.state = load_prediction_paper_ledger(self.path)
            baskets = list(self.state.get("arb_baskets") or [])
            if not baskets:
                return []
            remaining: list[dict[str, Any]] = []
            changed = False
            for b in baskets:
                if str(b.get("status") or "OPEN") != "OPEN":
                    remaining.append(b)
                    continue
                end_dt = _parse_iso_utc(b.get("end_date"))
                if end_dt is None:
                    leg_dts = [
                        dt for dt in (_parse_iso_utc(lg.get("end_date")) for lg in (b.get("legs") or []))
                        if dt is not None
                    ]
                    if leg_dts and len(leg_dts) == len(b.get("legs") or []):
                        end_dt = max(leg_dts)
                if end_dt is None or (ref_now - end_dt).total_seconds() < 60.0:
                    remaining.append(b)
                    continue
                cost_usd = round(float(b.get("cost_usd") or 0.0), 2)
                payout_usd = round(float(b.get("min_payout_usd") or cost_usd), 2)
                pnl_usd = round(payout_usd - cost_usd, 2)
                self.state["cash_usd"] = round(float(self.state.get("cash_usd") or 0.0) + payout_usd, 2)
                self.state["realized_pnl_usd"] = round(float(self.state.get("realized_pnl_usd") or 0.0) + pnl_usd, 2)
                closed_b = {
                    **b,
                    "status": "SETTLED",
                    "payout_usd": payout_usd,
                    "pnl_usd": pnl_usd,
                    "settled_utc": ts,
                }
                self.state.setdefault("settled_arb_baskets", []).append(closed_b)
                settled_out.append(closed_b)
                changed = True
            if changed:
                self.state["arb_baskets"] = remaining
                self.state["updated_utc"] = ts
                self.save()
        return settled_out

    def settle_market(
        self,
        *,
        market_id: str,
        outcome_yes_won: bool,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        """当事件公布官方结算结果后，结算盈亏并更新模型 vs 市场的 Brier Score 统计。"""
        with FileLock(self.path.with_suffix(".lock")):
            self.state = load_prediction_paper_ledger(self.path)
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
            p_mid = float(pos.get("mid_market_prob_side") or pos["entry_prob"])
            p_entry = float(pos["entry_prob"])
            model_brier = round((p_model - y) ** 2, 4)
            mkt_brier = round((p_mid - y) ** 2, 4)
            entry_cost_brier = round((p_entry - y) ** 2, 4)

            self.state["cash_usd"] = round(float(self.state["cash_usd"]) + payout, 2)
            self.state["realized_pnl_usd"] = round(float(self.state.get("realized_pnl_usd") or 0.0) + pnl, 2)
            self.state.setdefault("settled", []).append({
                **pos,
                "outcome_won": side_won,
                "expiry_outcome_won": side_won,
                "payout_usd": round(payout, 2),
                "pnl_usd": pnl,
                "model_brier": model_brier,
                "market_brier": mkt_brier,
                "entry_cost_brier": entry_cost_brier,
                "settled_utc": ts,
                "brier_available_utc": ts,
            })
            self.state["updated_utc"] = ts
            self.save()
            return {"ok": True, "pnl_usd": pnl, "model_brier": model_brier, "market_brier": mkt_brier}

    def record_shadow_observation(
        self,
        *,
        market_id: str,
        question: str,
        side: str,
        entry_prob: float,
        calibrated_prob_side: float,
        mid_market_prob_side: float | None = None,
        extra_meta: dict[str, Any] | None = None,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        """零资金影子对照组记账：仅记录模型 vs 市场概率对照，不占用现金池与敞口。"""
        s = str(side or "").strip().upper()
        if s in {"BET_YES", "YES"}:
            s = "YES"
        elif s in {"BET_NO", "NO"}:
            s = "NO"
        else:
            return {"ok": False, "reason": f"非法影子方向: {side}"}

        prob = max(0.02, min(0.98, float(entry_prob)))
        cal_p = max(0.01, min(0.99, float(calibrated_prob_side)))
        mid_p = max(0.01, min(0.99, float(mid_market_prob_side if mid_market_prob_side is not None else prob)))
        ref_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        ts = ref_now.isoformat(timespec="seconds")

        with FileLock(self.path.with_suffix(".lock")):
            self.state = load_prediction_paper_ledger(self.path)
            s_open = self.state.setdefault("shadow_5m_open", [])
            if any(str(x.get("market_id") or "") == str(market_id) for x in s_open):
                return {"ok": False, "reason": "SHADOW_ALREADY_RECORDED"}
            rec: dict[str, Any] = {
                "market_id": str(market_id),
                "question": str(question)[:160],
                "side": s,
                "entry_prob": round(prob, 4),
                "mid_market_prob_side": round(mid_p, 4),
                "calibrated_prob_side": round(cal_p, 4),
                "strategy_pillar": "SHADOW_5M",
                "opened_utc": ts,
            }
            if isinstance(extra_meta, dict):
                for mk_k in ("underlying_symbol", "end_date", "event_start_utc", "outcome_yes", "outcome_no", "short_interval_sec", "book_source"):
                    if mk_k in extra_meta and extra_meta[mk_k] is not None:
                        rec[mk_k] = extra_meta[mk_k]
            s_open.append(rec)
            self.state["updated_utc"] = ts
            self.save()
            return {"ok": True, "shadow": rec}

    def settle_shadow_observation(
        self,
        *,
        market_id: str,
        outcome_yes_won: bool,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        """按官方结果结算影子对照组并计算校准对照 Brier（不影响 cash_usd / realized_pnl_usd）。"""
        ref_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        ts = ref_now.isoformat(timespec="seconds")
        with FileLock(self.path.with_suffix(".lock")):
            self.state = load_prediction_paper_ledger(self.path)
            s_open = self.state.setdefault("shadow_5m_open", [])
            idx = next((i for i, x in enumerate(s_open) if str(x.get("market_id") or "") == str(market_id)), None)
            if idx is None:
                return {"ok": False, "reason": "SHADOW_NOT_FOUND"}
            pos = s_open.pop(idx)
            side = str(pos.get("side") or "YES").upper()
            side_won = (side == "YES" and outcome_yes_won) or (side == "NO" and not outcome_yes_won)
            y = 1.0 if side_won else 0.0
            p_m = float(pos.get("calibrated_prob_side") or 0.5)
            p_mkt = float(pos.get("mid_market_prob_side") or pos.get("entry_prob") or 0.5)
            closed = {
                **pos,
                "outcome_won": side_won,
                "model_brier": round((p_m - y) ** 2, 4),
                "market_brier": round((p_mkt - y) ** 2, 4),
                "settled_utc": ts,
            }
            s_settled = self.state.setdefault("shadow_5m_settled", [])
            s_settled.append(closed)
            if len(s_settled) > 300:
                self.state["shadow_5m_settled"] = s_settled[-300:]
            self.state["updated_utc"] = ts
            self.save()
            return {"ok": True, "shadow_settled": closed}


def summarize_ledger_by_pillar(
    state: dict[str, Any] | None,
    *,
    risk_free_apy_pct: float = 4.5,
    slow_lp_state: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """按五大支柱物理隔离输出分账统计，确保套利/尾盘债息与方向性 Brier 互不污染。"""
    st = backfill_ledger_pillars(dict(state or {}))
    positions = [p for p in (st.get("positions") or []) if isinstance(p, dict)]
    settled = [s for s in (st.get("settled") or []) if isinstance(s, dict)]
    open_arbs = [b for b in (st.get("arb_baskets") or []) if isinstance(b, dict) and str(b.get("status") or "OPEN") == "OPEN"]
    settled_arbs = [b for b in (st.get("settled_arb_baskets") or []) if isinstance(b, dict)]
    shadow_open = [x for x in (st.get("shadow_5m_open") or []) if isinstance(x, dict)]
    shadow_settled = [x for x in (st.get("shadow_5m_settled") or []) if isinstance(x, dict)]

    # 1. A 组合逻辑套利
    arb_realized = round(sum(float(b.get("pnl_usd") or 0.0) for b in settled_arbs), 2)
    arb_fulfill_hits = sum(1 for b in settled_arbs if float(b.get("pnl_usd") or 0.0) > 0)
    arb_fulfill_rate = round((arb_fulfill_hits / len(settled_arbs)) * 100.0, 1) if settled_arbs else None
    arb_open_stake = round(sum(float(b.get("cost_usd") or 0.0) for b in open_arbs), 2)

    # 2. B Deribit 期权曲面（影子对冲）
    der_open = [p for p in positions if infer_record_pillar(p) == "DERIBIT_SURFACE"]
    der_set = [s for s in settled if infer_record_pillar(s) == "DERIBIT_SURFACE"]
    der_pnl = round(sum(float(s.get("pnl_usd") or 0.0) for s in der_set), 2)
    der_brier_rows = [s for s in der_set if s.get("model_brier") is not None and s.get("market_brier") is not None]
    der_brier = round(sum(float(s["model_brier"]) for s in der_brier_rows) / len(der_brier_rows), 4) if der_brier_rows else None

    # 3. C 尾盘债息搬砖
    tc_open = [p for p in positions if infer_record_pillar(p) == "TAIL_CARRY"]
    tc_set = [s for s in settled if infer_record_pillar(s) == "TAIL_CARRY"]
    tc_pnl = round(sum(float(s.get("pnl_usd") or 0.0) for s in tc_set), 2)
    tc_apys = [float(x["net_apy_pct"]) for x in (tc_open + tc_set) if x.get("net_apy_pct") is not None]
    tc_avg_apy = round(sum(tc_apys) / len(tc_apys), 2) if tc_apys else None

    # 4. D 慢盘 LP 做市 + Markout 毒流
    lp = dict(slow_lp_state or {})
    lp_pos = lp.get("positions") or {}
    lp_mk = lp.get("markout_summary") or {}
    lp_open_cnt = len(lp_pos) if isinstance(lp_pos, dict) else 0
    if lp.get("total_pnl_usd") is not None:
        lp_pnl = round(float(lp.get("total_pnl_usd") or 0.0), 2)
    else:
        lp_pnl = round(
            float(lp.get("pure_spread_pnl_usd") if lp.get("pure_spread_pnl_usd") is not None else (lp.get("realized_pnl_usd") or 0.0))
            + float(lp.get("lp_rewards_accrued_usd") if lp.get("lp_rewards_accrued_usd") is not None else (lp.get("total_rewards_usd") or 0.0)),
            2,
        )

    # 5. E 5m/15m 影子对照组（合并历史 LEGACY_5M 与零资金 SHADOW_5M）
    leg_open = [p for p in positions if infer_record_pillar(p) == "LEGACY_5M"]
    leg_set = [s for s in settled if infer_record_pillar(s) == "LEGACY_5M"]
    leg_pnl = round(sum(float(s.get("pnl_usd") or 0.0) for s in leg_set), 2)
    sh_brier_rows = [s for s in (shadow_settled + leg_set) if s.get("model_brier") is not None and s.get("market_brier") is not None]
    sh_brier_m = round(sum(float(s["model_brier"]) for s in sh_brier_rows) / len(sh_brier_rows), 4) if sh_brier_rows else None
    sh_brier_mkt = round(sum(float(s["market_brier"]) for s in sh_brier_rows) / len(sh_brier_rows), 4) if sh_brier_rows else None

    return {
        "risk_free_apy_pct": round(float(risk_free_apy_pct), 2),
        "pillars": [
            {
                "id": "COMBO_ARB",
                "title_cn": "A · 组合逻辑约束套利",
                "title_en": "A · Combinatorial Arb",
                "role": "PURE_MATH_ARB",
                "open_count": len(open_arbs),
                "settled_count": len(settled_arbs),
                "open_stake_usd": arb_open_stake,
                "realized_pnl_usd": arb_realized,
                "metric_label_cn": "保底兑现率",
                "metric_value": f"{arb_fulfill_rate:.1f}%" if arb_fulfill_rate is not None else "--",
                "gate_status": "READY" if len(settled_arbs) >= 5 and (arb_fulfill_rate or 0) >= 95.0 else "TRACKING",
            },
            {
                "id": "DERIBIT_SURFACE",
                "title_cn": "B · Deribit 期权影子对冲",
                "title_en": "B · Deribit Shadow Hedge",
                "role": "CROSS_MARKET_IV",
                "open_count": len(der_open),
                "settled_count": len(der_set),
                "open_stake_usd": round(sum(float(p.get("stake_usd") or 0.0) for p in der_open), 2),
                "realized_pnl_usd": der_pnl,
                "metric_label_cn": "方向 Brier / 基差",
                "metric_value": f"{der_brier:.4f}" if der_brier is not None else "--",
                "gate_status": "TRACKING" if len(der_brier_rows) < 20 else ("PASS" if (der_brier or 1.0) < 0.21 else "REVIEW"),
            },
            {
                "id": "TAIL_CARRY",
                "title_cn": "C · 尾盘客观源债息",
                "title_en": "C · Tail Bond Carry",
                "role": "LIQUIDITY_CARRY",
                "open_count": len(tc_open),
                "settled_count": len(tc_set),
                "open_stake_usd": round(sum(float(p.get("stake_usd") or 0.0) for p in tc_open), 2),
                "realized_pnl_usd": tc_pnl,
                "metric_label_cn": f"扣争议净年化 vs RF {float(risk_free_apy_pct):.1f}%",
                "metric_value": f"{tc_avg_apy:.1f}%" if tc_avg_apy is not None else "--",
                "gate_status": "PASS" if (tc_avg_apy or 0.0) >= float(risk_free_apy_pct) + 2.5 else "TRACKING",
            },
            {
                "id": "SLOW_LP_MAKER",
                "title_cn": "D · 慢盘 LP 做市 (Markout)",
                "title_en": "D · Slow LP Maker (Markout)",
                "role": "MARKET_MAKING",
                "open_count": lp_open_cnt,
                "settled_count": int(lp.get("total_fills") or 0),
                "open_stake_usd": round(float(lp.get("inventory_notional_usd") or 0.0), 2),
                "realized_pnl_usd": lp_pnl,
                "metric_label_cn": "5m 毒流 Markout / 拉黑",
                "metric_value": (
                    f"{float(lp_mk['avg_5m_cents']):+.2f}c · {int(lp_mk.get('blacklisted_count') or 0)} 盘拉黑"
                    if lp_mk.get("avg_5m_cents") is not None
                    else f"-- · {int(lp_mk.get('blacklisted_count') or 0)} 盘拉黑"
                ),
                "gate_status": "TOXIC_ALERT" if int(lp_mk.get("blacklisted_count") or 0) > 0 and float(lp_mk.get("avg_5m_cents") or 0.0) < -1.0 else "TRACKING",
            },
            {
                "id": "SHADOW_5M",
                "title_cn": "E · 5m/15m 影子对照组",
                "title_en": "E · 5m/15m Shadow Control",
                "role": "RESEARCH_CONTROL",
                "open_count": len(shadow_open) + len(leg_open),
                "settled_count": len(shadow_settled) + len(leg_set),
                "open_stake_usd": round(sum(float(p.get("stake_usd") or 0.0) for p in leg_open), 2),
                "realized_pnl_usd": leg_pnl,
                "metric_label_cn": "模型 vs 市场 Brier",
                "metric_value": (
                    f"{sh_brier_m:.4f} vs {sh_brier_mkt:.4f}"
                    if (sh_brier_m is not None and sh_brier_mkt is not None)
                    else "--"
                ),
                "gate_status": "SHADOW_ONLY" if not leg_open else "LEGACY_ACTIVE",
            },
        ],
    }
