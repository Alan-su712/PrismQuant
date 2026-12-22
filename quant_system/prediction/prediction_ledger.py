"""独立预测市场模拟盘账本与 Brier Score 概率校准追踪引擎（物理隔离于美股与合约账本）。"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from quant_system.io_utils import FileLock, atomic_write_json, safe_read_json
from quant_system.paths import PREDICTION_ARCHIVE_DIR, PREDICTION_PAPER_LEDGER_PATH

POLYMARKET_TAKER_FEE_COEFF = 0.0625
DEFAULT_POLYGON_GAS_USD = 0.02

CRYPTO_HIGH_BETA_GROUP: frozenset[str] = frozenset({"BTC", "ETH", "SOL", "XRP"})
DEFAULT_CRYPTO_GROUP_SAME_SIDE_CAP_PCT = 0.06
DEFAULT_CRYPTO_TOTAL_EXPOSURE_CAP_PCT = 0.10


def compute_taker_fee_rate(prob: float) -> float:
    """Polymarket 动态 Taker 费率：0.0625 * p * (1 - p)（50c 峰值 1.5625%），优先委托权威实现。"""
    try:
        from quant_system.prediction import superforecaster as _sf

        fn = getattr(_sf, "compute_polymarket_taker_fee_rate", None)
        if callable(fn):
            val = float(fn(prob))
            if math.isfinite(val) and val >= 0.0:
                return val
    except Exception:  # noqa: BLE001
        pass
    p_raw = float(prob)
    if not math.isfinite(p_raw):
        return 0.0
    p = max(0.0, min(1.0, p_raw))
    return POLYMARKET_TAKER_FEE_COEFF * p * (1.0 - p)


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


_ALL_CRYPTO_CODES: frozenset[str] = frozenset(code for code, _ in _UNDERLYING_PATTERNS)


def _normalize_crypto_factor_symbol(explicit: str = "", question: str = "") -> str:
    """将 BTCUSDT / ETH-USD / 题干文本统一归一化为基础加密币种代码（如 BTC/ETH/SOL/XRP）。"""
    raw = str(explicit or "").strip().upper()
    if raw:
        cleaned = re.sub(r"(?:USDT|USDC|USD|PERP|-USD|-USDT)$", "", raw)
        if cleaned in _ALL_CRYPTO_CODES:
            return cleaned
        inferred_from_raw = infer_underlying_symbol(raw, "")
        if inferred_from_raw:
            return inferred_from_raw
        return raw
    return infer_underlying_symbol(question, "")


_BEARISH_QUESTION_RE = re.compile(
    r"\b(?:below|under|dip\s+to|drop\s+to|fall\s+to|crash\s+to|lower\s+than|less\s+than)\b",
    flags=re.IGNORECASE,
)


def _crypto_beta_direction(side: str, question: str = "", payoff_type: str = "") -> str:
    """将 (side, payoff_type/question) 映射为加密标的真实经济方向 LONG_BETA / SHORT_BETA。"""
    sd = str(side or "").strip().upper()
    if sd not in {"YES", "NO"}:
        return ""
    pt = str(payoff_type or "").strip().upper()
    if pt in {"EURO_BELOW", "TOUCH_DOWN"}:
        is_bearish = True
    elif pt in {"EURO_ABOVE", "TOUCH_UP"}:
        is_bearish = False
    else:
        is_bearish = bool(_BEARISH_QUESTION_RE.search(str(question or "")))
    is_long_beta = (sd == "NO") if is_bearish else (sd == "YES")
    return "LONG_BETA" if is_long_beta else "SHORT_BETA"


def check_correlated_exposure_cap(
    positions: list[dict[str, Any]],
    *,
    underlying_symbol: str = "",
    question: str = "",
    payoff_type: str = "",
    end_date: str | None,
    side: str,
    stake_usd: float,
    initial_capital: float = 1000.0,
    equity_usd: float | None = None,
    max_symbol_pct: float = 0.06,
    max_crypto_same_side_pct: float = DEFAULT_CRYPTO_GROUP_SAME_SIDE_CAP_PCT,
    max_crypto_total_pct: float = DEFAULT_CRYPTO_TOTAL_EXPOSURE_CAP_PCT,
    min_stake_usd: float = 2.0,
) -> dict[str, Any]:
    """跨支柱（Deribit + PrismMind 等）统一相关性风险预算封顶与跨币高 Beta 加密因子组硬锁。

    规则：
    1. 同一 (underlying_symbol, expiry_week_bucket, side) 全系统最多持有 1 笔主仓，
       彻底防止多套策略在同一周对同一币种隐性叠加多倍方向敞口；
    2. 同一 underlying_symbol 跨全部支柱总在途本金 <= max(25, NAV * max_symbol_pct)；
    3. 跨币加密高 Beta 因子组 (BTC/ETH/SOL/XRP) 同向净敞口 <= NAV * max_crypto_same_side_pct（默认 6%），
       彻底堵死同日 BTC NO + ETH NO 连爆；
    4. 全加密资产总敞口 <= NAV * max_crypto_total_pct（默认 10%）；
    超额时自动缩放至剩余预算，不足 min_stake_usd 则拒单。
    """
    sym = _normalize_crypto_factor_symbol(underlying_symbol, question)
    sd = str(side or "").strip().upper()
    raw_req = float(stake_usd or 0.0)
    if not math.isfinite(raw_req):
        return {"ok": False, "adjusted_stake_usd": 0.0, "reason": "INVALID_STAKE"}
    req_stake = round(max(0.0, raw_req), 2)
    if not sym:
        return {"ok": req_stake >= float(min_stake_usd), "adjusted_stake_usd": req_stake, "reason": "NO_UNDERLYING"}

    nav_raw = equity_usd if (equity_usd is not None and math.isfinite(float(equity_usd)) and float(equity_usd) > 0.0) else initial_capital
    nav = max(50.0, float(nav_raw or 1000.0))

    wk = expiry_week_bucket(end_date)
    req_beta_dir = _crypto_beta_direction(sd, question, payoff_type)
    used_sym_usd = 0.0
    used_crypto_same_side_usd = 0.0
    used_crypto_opp_side_usd = 0.0
    used_crypto_lit_same_usd = 0.0
    used_crypto_lit_opp_usd = 0.0
    used_crypto_total_usd = 0.0

    for p in positions or []:
        if not isinstance(p, dict):
            continue
        p_sym = _normalize_crypto_factor_symbol(str(p.get("underlying_symbol") or ""), str(p.get("question") or ""))
        p_stake = max(0.0, float(p.get("stake_usd") or 0.0))
        p_side = str(p.get("side") or "").strip().upper()
        if p_sym in _ALL_CRYPTO_CODES:
            used_crypto_total_usd += p_stake
        if p_sym in CRYPTO_HIGH_BETA_GROUP:
            p_beta_dir = _crypto_beta_direction(p_side, str(p.get("question") or ""), str(p.get("payoff_type") or ""))
            if p_beta_dir and p_beta_dir == req_beta_dir:
                used_crypto_same_side_usd += p_stake
            elif p_beta_dir in {"LONG_BETA", "SHORT_BETA"}:
                used_crypto_opp_side_usd += p_stake
            if p_side == sd:
                used_crypto_lit_same_usd += p_stake
            elif p_side in {"YES", "NO"}:
                used_crypto_lit_opp_usd += p_stake
        if p_sym != sym:
            continue
        used_sym_usd += p_stake
        p_wk = expiry_week_bucket(p.get("end_date"))
        if p_side == sd and (wk == p_wk or wk == "UNKNOWN" or p_wk == "UNKNOWN"):
            return {
                "ok": False,
                "adjusted_stake_usd": 0.0,
                "reason": f"CORRELATED_WEEK_SIDE_CAP:{sym}:{wk}:{sd}",
                "used_symbol_usd": round(used_sym_usd, 2),
                "normalized_symbol": sym,
            }

    cap_usd = max(25.0, round(nav * float(max_symbol_pct), 2))
    rem_sym_usd = round(max(0.0, cap_usd - used_sym_usd), 2)
    if rem_sym_usd < float(min_stake_usd):
        return {
            "ok": False,
            "adjusted_stake_usd": 0.0,
            "reason": f"CORRELATED_SYMBOL_NOTIONAL_CAP:{sym}({used_sym_usd:.2f}/{cap_usd:.2f})",
            "used_symbol_usd": round(used_sym_usd, 2),
            "cap_symbol_usd": cap_usd,
            "normalized_symbol": sym,
        }

    eff_rem_usd = rem_sym_usd
    scale_reason = "SCALED_TO_SYMBOL_CAP"
    cap_beta_usd = round(nav * float(max_crypto_same_side_pct), 2)
    # 经济 Beta 净同向与字面 YES/NO 净同侧取保守上界（防 ABOVE YES + DIP NO 方向互抵，也防跨币同侧事件拥挤）
    net_beta_same_usd = round(
        max(0.0, used_crypto_same_side_usd - used_crypto_opp_side_usd, used_crypto_lit_same_usd - used_crypto_lit_opp_usd),
        2,
    )
    cap_crypto_total_usd = round(nav * float(max_crypto_total_pct), 2)

    if sym in CRYPTO_HIGH_BETA_GROUP:
        rem_beta_usd = round(max(0.0, cap_beta_usd - net_beta_same_usd), 2)
        if rem_beta_usd < float(min_stake_usd):
            return {
                "ok": False,
                "adjusted_stake_usd": 0.0,
                "reason": (
                    f"CORRELATED_CRYPTO_BETA_SAME_SIDE_CAP:{sym}:{sd}"
                    f"({net_beta_same_usd:.2f}/{cap_beta_usd:.2f})"
                ),
                "used_symbol_usd": round(used_sym_usd, 2),
                "cap_symbol_usd": cap_usd,
                "used_crypto_beta_net_same_side_usd": net_beta_same_usd,
                "cap_crypto_beta_same_side_usd": cap_beta_usd,
                "used_crypto_total_usd": round(used_crypto_total_usd, 2),
                "cap_crypto_total_usd": cap_crypto_total_usd,
                "normalized_symbol": sym,
            }
        if rem_beta_usd < eff_rem_usd:
            eff_rem_usd = rem_beta_usd
            scale_reason = "SCALED_TO_CRYPTO_BETA_CAP"

    if sym in _ALL_CRYPTO_CODES:
        rem_total_usd = round(max(0.0, cap_crypto_total_usd - used_crypto_total_usd), 2)
        if rem_total_usd < float(min_stake_usd):
            return {
                "ok": False,
                "adjusted_stake_usd": 0.0,
                "reason": (
                    f"CORRELATED_CRYPTO_TOTAL_CAP:{sym}"
                    f"({used_crypto_total_usd:.2f}/{cap_crypto_total_usd:.2f})"
                ),
                "used_symbol_usd": round(used_sym_usd, 2),
                "cap_symbol_usd": cap_usd,
                "used_crypto_beta_net_same_side_usd": net_beta_same_usd,
                "cap_crypto_beta_same_side_usd": cap_beta_usd,
                "used_crypto_total_usd": round(used_crypto_total_usd, 2),
                "cap_crypto_total_usd": cap_crypto_total_usd,
                "normalized_symbol": sym,
            }
        if rem_total_usd < eff_rem_usd:
            eff_rem_usd = rem_total_usd
            scale_reason = "SCALED_TO_CRYPTO_TOTAL_CAP"

    adj = round(min(req_stake, eff_rem_usd), 2)
    return {
        "ok": adj >= float(min_stake_usd),
        "adjusted_stake_usd": adj,
        "reason": "OK" if adj >= req_stake else scale_reason,
        "used_symbol_usd": round(used_sym_usd, 2),
        "cap_symbol_usd": cap_usd,
        "used_crypto_beta_net_same_side_usd": net_beta_same_usd,
        "cap_crypto_beta_same_side_usd": cap_beta_usd,
        "used_crypto_total_usd": round(used_crypto_total_usd, 2),
        "cap_crypto_total_usd": cap_crypto_total_usd,
        "normalized_symbol": sym,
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


def _default_pred_ledger(
    initial_capital: float = 1000.0,
    now_iso: str = "",
    *,
    cohort: str = "v2_deribit_clean",
) -> dict[str, Any]:
    cap = round(max(50.0, float(initial_capital)), 2)
    return {
        "schema_version": 2,
        "cohort": str(cohort or "v2_deribit_clean"),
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


def _load_ledger_unlocked(
    target: Path,
    *,
    initial_capital: float = 1000.0,
) -> dict[str, Any]:
    raw = safe_read_json(target, default=None, backup_corrupt=True)
    if isinstance(raw, dict) and "cash_usd" in raw:
        return backfill_ledger_pillars(raw)
    return _default_pred_ledger(initial_capital=initial_capital)


def load_prediction_paper_ledger(
    path: Path | None = None,
    *,
    initial_capital: float = 1000.0,
) -> dict[str, Any]:
    target = Path(path or PREDICTION_PAPER_LEDGER_PATH)
    with FileLock(target.with_suffix(".lock")):
        return _load_ledger_unlocked(target, initial_capital=initial_capital)


def _cleanup_stale_ledger_tmp_files(ledger_path: Path) -> int:
    """清理同目录残留的预测账本 .tmp 文件（消灭 Windows 并发中断残留）。"""
    removed = 0
    parent = ledger_path.parent
    if not parent.is_dir():
        return 0
    patterns = (f".{ledger_path.stem}-*.tmp", ".prediction_paper_ledger-*.tmp")
    seen: set[Path] = set()
    for pat in patterns:
        for fp in parent.glob(pat):
            if fp in seen:
                continue
            seen.add(fp)
            try:
                fp.unlink(missing_ok=True)
                removed += 1
            except OSError:
                pass
    return removed


def archive_and_start_v2_clean_ledger(
    ledger_path: Path | None = None,
    *,
    initial_capital_usd: float = 1000.0,
    reason: str = "v2_deribit_clean",
    now: datetime | None = None,
) -> dict[str, Any]:
    """在 FileLock 下完整归档旧账本、清理残留 .tmp 文件，并原子写入全新纯净 V2 账本。"""
    target = Path(ledger_path or PREDICTION_PAPER_LEDGER_PATH)
    ref_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    ts_iso = ref_now.isoformat(timespec="seconds")
    ts_file = ref_now.strftime("%Y%m%d_%H%M%S")
    cap_raw = float(initial_capital_usd)
    if not math.isfinite(cap_raw):
        cap_raw = 1000.0
    cap = round(max(50.0, min(1_000_000.0, cap_raw)), 2)
    cohort_name = str(reason or "v2_deribit_clean").strip() or "v2_deribit_clean"

    target.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(target.with_suffix(".lock")):
        current = _load_ledger_unlocked(target, initial_capital=cap)
        arch_dir = target.parent / "archive"
        arch_dir.mkdir(parents=True, exist_ok=True)
        backup_path = arch_dir / f"prediction_paper_ledger_v1_pre_clean_{ts_file}.json"
        atomic_write_json(backup_path, current)

        cleaned_tmp = _cleanup_stale_ledger_tmp_files(target)

        fresh = _default_pred_ledger(initial_capital=cap, now_iso=ts_iso, cohort=cohort_name)
        fresh["archived_from_path"] = str(backup_path)
        fresh["archive_reason"] = cohort_name
        atomic_write_json(target, fresh)

        return {
            "ok": True,
            "archive_path": str(backup_path),
            "ledger_path": str(target),
            "cleaned_tmp_count": cleaned_tmp,
            "archived_settled_count": len(current.get("settled") or []),
            "archived_positions_count": len(current.get("positions") or []),
            "archived_arb_baskets_count": len(current.get("arb_baskets") or []),
            "archived_equity_usd": float(current.get("equity_usd") or cap),
            "schema_version": 2,
            "cohort": cohort_name,
            "initial_capital_usd": cap,
            "ledger_summary": {
                "schema_version": fresh["schema_version"],
                "cohort": fresh["cohort"],
                "initial_capital_usd": fresh["initial_capital_usd"],
                "cash_usd": fresh["cash_usd"],
                "equity_usd": fresh["equity_usd"],
                "positions_count": 0,
                "settled_count": 0,
                "updated_utc": ts_iso,
            },
        }


class PredictionPaperLedger:
    """支持 YES/NO 二元仓位模拟、实时隐含赔率盯市与 Brier Score 长期校准统计的独立账本。"""

    def __init__(
        self,
        ledger_path: Path | None = None,
        *,
        initial_capital: float = 1000.0,
    ) -> None:
        self.path = Path(ledger_path or PREDICTION_PAPER_LEDGER_PATH)
        self.initial_capital = round(max(20.0, float(initial_capital or 1000.0)), 2)
        self.state = load_prediction_paper_ledger(self.path, initial_capital=self.initial_capital)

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
        basket_val = sum(
            float(b.get("cost_usd") or 0.0)
            for b in baskets
            if str(b.get("status") or "OPEN") in {"OPEN", "PENDING_OFFICIAL_RESOLUTION"}
        )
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

    def _save_unlocked(self) -> None:
        self._recompute()
        atomic_write_json(self.path, self.state)

    def save(self) -> None:
        with FileLock(self.path.with_suffix(".lock")):
            self._save_unlocked()

    def reset(self, *, initial_capital: float | None = None, now: datetime | None = None) -> dict[str, Any]:
        """将预测模拟账本重置为纯净起始状态（清空活跃持仓、历史结算、套利篮子与旧 Brier 统计）。"""
        cap = round(max(20.0, min(1_000_000.0, float(initial_capital or self.initial_capital or 1000.0))), 2)
        self.initial_capital = cap
        ref_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat(timespec="seconds")
        with FileLock(self.path.with_suffix(".lock")):
            self.state = _default_pred_ledger(cap, ref_now)
            self._save_unlocked()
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
            current = _load_ledger_unlocked(self.path, initial_capital=fallback_cap)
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
            self.initial_capital = cap
            self.state = _default_pred_ledger(cap, ts)
            self._save_unlocked()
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
        include_fees: bool = True,
        gas_usd: float = DEFAULT_POLYGON_GAS_USD,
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
        raw_gas = float(gas_usd)
        if not (math.isfinite(raw_prob) and math.isfinite(raw_stake) and math.isfinite(raw_cal) and math.isfinite(raw_gas)):
            return {"ok": False, "reason": "下注金额、概率与 Gas 参数必须为有限实数"}

        meta = dict(extra_meta) if isinstance(extra_meta, dict) else {}
        explicit_sym = str(meta.get("underlying_symbol") or "").strip()
        inferred_sym = infer_underlying_symbol(str(question or ""), explicit_sym)
        end_date_val = meta.get("end_date")

        with FileLock(self.path.with_suffix(".lock")):
            self.state = _load_ledger_unlocked(self.path, initial_capital=self.initial_capital)
            prob = max(0.02, min(0.98, raw_prob))
            stake = round(raw_stake, 2)
            if stake <= 0.5:
                return {"ok": False, "reason": "凯利建议下注额过低（<= $0.50），跳过建仓"}
            cash = float(self.state.get("cash_usd") or 0.0)
            if stake > cash:
                stake = round(cash, 2)
            if stake <= 0.5:
                return {"ok": False, "reason": "预测资金池可用现金不足"}

            # 禁止同一 market_id 重复叠加下注或早退/已结算后重入建仓
            positions = self.state.setdefault("positions", [])
            settled = self.state.setdefault("settled", [])
            mid_str = str(market_id)
            if any(str(p.get("market_id")) == mid_str for p in positions):
                return {"ok": False, "reason": "该事件已存在模拟持仓，避免相关性集中叠加"}
            if any(str(s.get("market_id")) == mid_str for s in settled):
                return {"ok": False, "reason": "该事件已早退或已结算，禁止重复建仓"}

            # 账本级不可绕过跨币高 Beta 因子组相关性硬锁
            init_cap = max(50.0, float(self.state.get("initial_capital_usd") or self.initial_capital or 1000.0))
            cur_equity = float(self.state.get("equity_usd") or init_cap)
            cap_res = check_correlated_exposure_cap(
                positions,
                underlying_symbol=inferred_sym,
                question=str(question or ""),
                payoff_type=str(meta.get("payoff_type") or ""),
                end_date=str(end_date_val) if end_date_val else None,
                side=s,
                stake_usd=stake,
                initial_capital=init_cap,
                equity_usd=cur_equity,
                min_stake_usd=min(2.0, stake),
            )
            if not cap_res.get("ok"):
                return {
                    "ok": False,
                    "reason": str(cap_res.get("reason") or "CORRELATED_EXPOSURE_CAP"),
                    "correlation_guard": cap_res,
                }
            req_before_cap = stake
            stake = round(float(cap_res.get("adjusted_stake_usd") or 0.0), 2)
            if stake <= 0.5:
                return {
                    "ok": False,
                    "reason": str(cap_res.get("reason") or "CORRELATED_EXPOSURE_CAP"),
                    "correlation_guard": cap_res,
                }

            # 真实扣减 Polymarket 动态 Taker 费率 (0.0625 * p * (1 - p)) + 估算 Polygon Gas
            if include_fees:
                fee_rate = compute_taker_fee_rate(prob)
                fee_usd = round(stake * fee_rate, 4)
                eff_gas_usd = round(max(0.0, raw_gas), 4)
            else:
                fee_rate = 0.0
                fee_usd = 0.0
                eff_gas_usd = 0.0
            net_stake_usd = round(max(0.0, stake - fee_usd - eff_gas_usd), 4)
            if net_stake_usd <= 0.0:
                return {"ok": False, "reason": "扣除 Taker 手续费与 Polygon Gas 后净本金 <= 0，拒绝建仓"}

            ref_now = now or datetime.now(timezone.utc)
            ts = ref_now.astimezone(timezone.utc).isoformat(timespec="seconds")
            shares = round(net_stake_usd / prob, 4)
            self.state["cash_usd"] = round(cash - stake, 2)
            rec: dict[str, Any] = {
                "market_id": str(market_id),
                "question": str(question)[:160],
                "side": s,
                "entry_prob": round(prob, 4),
                "current_prob": round(prob, 4),
                "calibrated_prob_side": round(max(0.01, min(0.99, raw_cal)), 4),
                "raw_model_prob_side": round(max(0.01, min(0.99, raw_cal)), 4),
                "mid_market_prob_side": round(prob, 4),
                "stake_usd": stake,
                "fee_rate": round(fee_rate, 6),
                "fee_usd": fee_usd,
                "gas_usd": eff_gas_usd,
                "net_stake_usd": net_stake_usd,
                "shares": shares,
                "opened_utc": ts,
            }
            if stake < req_before_cap:
                rec["correlation_scaled_from_usd"] = req_before_cap
                rec["correlation_guard_reason"] = str(cap_res.get("reason") or "")
            if inferred_sym:
                rec["underlying_symbol"] = inferred_sym
            if meta:
                for prob_k in ("raw_model_prob_side", "mid_market_prob_side"):
                    if prob_k in meta and meta[prob_k] is not None:
                        try:
                            pv = float(meta[prob_k])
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
                    if mk_k in meta and meta[mk_k] is not None:
                        rec[mk_k] = meta[mk_k]
            if not str(rec.get("underlying_symbol") or "").strip() and inferred_sym:
                rec["underlying_symbol"] = inferred_sym
            if not str(rec.get("strategy_pillar") or "").strip():
                rec["strategy_pillar"] = infer_record_pillar(rec)
            positions.append(rec)
            self.state["updated_utc"] = ts
            self._save_unlocked()
            return {"ok": True, "position": rec, "ledger": self.state, "correlation_guard": cap_res}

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
            self.state = _load_ledger_unlocked(self.path, initial_capital=self.initial_capital)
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
                self._save_unlocked()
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
        include_fees: bool = True,
        gas_usd: float = DEFAULT_POLYGON_GAS_USD,
    ) -> dict[str, Any]:
        """盘中按 CLOB 实时买一成交价主动提前平仓兑现（真实扣减卖盘滑点、Taker 费率与 Gas，并允许到期后回填 Brier）。"""
        raw_exit = float(exit_prob)
        raw_slip = float(exit_slippage_bps or 0.0)
        raw_gas = float(gas_usd)
        if not (math.isfinite(raw_exit) and 0.01 <= raw_exit <= 0.99):
            return {"ok": False, "reason": f"非法平仓成交价: {exit_prob}"}
        if not (math.isfinite(raw_slip) and raw_slip >= 0.0 and math.isfinite(raw_gas) and raw_gas >= 0.0):
            return {"ok": False, "reason": "平仓滑点与 Gas 参数必须为非负有限实数"}

        with FileLock(self.path.with_suffix(".lock")):
            self.state = _load_ledger_unlocked(self.path, initial_capital=self.initial_capital)
            positions = self.state.setdefault("positions", [])
            target_idx = next((i for i, p in enumerate(positions) if str(p.get("market_id")) == str(market_id)), None)
            if target_idx is None:
                return {"ok": False, "reason": f"未找到市场 {market_id} 的活跃预测持仓"}
            pos = positions.pop(target_idx)
            ref_now = now or datetime.now(timezone.utc)
            ts = ref_now.astimezone(timezone.utc).isoformat(timespec="seconds")

            ex_p = round(raw_exit, 4)
            eff_exit_p = max(0.01, min(0.99, raw_exit * (1.0 - raw_slip / 10000.0)))
            shares = float(pos.get("shares") or 0.0)
            stake = float(pos.get("stake_usd") or 0.0)
            gross_proceeds = shares * eff_exit_p
            if include_fees:
                exit_fee_rate = compute_taker_fee_rate(eff_exit_p)
                exit_fee_usd = round(gross_proceeds * exit_fee_rate, 4)
                exit_gas_usd = round(raw_gas, 4)
            else:
                exit_fee_rate = 0.0
                exit_fee_usd = 0.0
                exit_gas_usd = 0.0
            proceeds = round(max(0.0, gross_proceeds - exit_fee_usd - exit_gas_usd), 2)
            pnl = round(proceeds - stake, 2)

            self.state["cash_usd"] = round(float(self.state["cash_usd"]) + proceeds, 2)
            self.state["realized_pnl_usd"] = round(float(self.state.get("realized_pnl_usd") or 0.0) + pnl, 2)
            closed_rec = {
                **pos,
                "settlement_type": "EARLY_EXIT",
                "exit_reason": str(reason or "MANUAL_EARLY_EXIT"),
                "exit_prob": ex_p,
                "effective_exit_prob": round(eff_exit_p, 4),
                "exit_slippage_bps": round(raw_slip, 1),
                "exit_fee_rate": round(exit_fee_rate, 6),
                "exit_fee_usd": exit_fee_usd,
                "exit_gas_usd": exit_gas_usd,
                "gross_proceeds_usd": round(gross_proceeds, 2),
                "exit_book_source": str(book_source or "CLOB_L2"),
                "outcome_won": bool(pnl > 0),
                "payout_usd": proceeds,
                "pnl_usd": pnl,
                "model_brier": None,
                "market_brier": None,
                "pending_brier_backfill": True,
                "settled_utc": ts,
            }
            self.state.setdefault("settled", []).append(closed_rec)
            self.state["updated_utc"] = ts
            self._save_unlocked()
            return {
                "ok": True,
                "pnl_usd": pnl,
                "proceeds_usd": proceeds,
                "gross_proceeds_usd": round(gross_proceeds, 2),
                "exit_fee_usd": exit_fee_usd,
                "exit_gas_usd": exit_gas_usd,
                "exit_prob": ex_p,
                "effective_exit_prob": round(eff_exit_p, 4),
                "closed": closed_rec,
                "ledger": self.state,
            }

    def _backfill_early_exit_brier_unlocked(
        self,
        *,
        market_id: str,
        outcome_yes_won: bool,
        settled_utc: str = "",
        ref_now: datetime,
    ) -> list[dict[str, Any]]:
        """无锁内部助手：回填同一 market_id 所有尚未回填 Brier 的 EARLY_EXIT 记录。"""
        settled = self.state.setdefault("settled", [])
        ts = ref_now.isoformat(timespec="seconds")
        updated: list[dict[str, Any]] = []
        for rec in settled:
            if not isinstance(rec, dict):
                continue
            if str(rec.get("market_id") or "") != str(market_id):
                continue
            if str(rec.get("settlement_type") or "") != "EARLY_EXIT":
                continue
            if rec.get("model_brier") is not None and rec.get("market_brier") is not None:
                continue
            if settled_utc and str(rec.get("settled_utc") or "") != str(settled_utc):
                continue

            side = str(rec.get("side") or "YES").upper()
            side_won = (side == "YES" and outcome_yes_won) or (side == "NO" and not outcome_yes_won)
            y = 1.0 if side_won else 0.0
            p_model = float(rec.get("calibrated_prob_side") or 0.5)
            p_mid = float(rec.get("mid_market_prob_side") or rec.get("entry_prob") or 0.5)
            p_entry = float(rec.get("entry_prob") or 0.5)
            model_brier = round((p_model - y) ** 2, 4)
            mkt_brier = round((p_mid - y) ** 2, 4)
            entry_cost_brier = round((p_entry - y) ** 2, 4)

            end_dt = _parse_iso_utc(rec.get("end_date"))
            avail_dt = max(end_dt + timedelta(seconds=12), ref_now) if end_dt is not None else ref_now
            rec["model_brier"] = model_brier
            rec["market_brier"] = mkt_brier
            rec["entry_cost_brier"] = entry_cost_brier
            rec["expiry_outcome_won"] = bool(side_won)
            rec["pending_brier_backfill"] = False
            rec["brier_backfilled_utc"] = ts
            rec["brier_available_utc"] = avail_dt.isoformat(timespec="seconds")
            updated.append({
                "market_id": str(market_id),
                "expiry_outcome_won": bool(side_won),
                "model_brier": model_brier,
                "market_brier": mkt_brier,
                "entry_cost_brier": entry_cost_brier,
            })
            if settled_utc:
                break
        return updated

    def backfill_early_exit_brier(
        self,
        *,
        market_id: str,
        outcome_yes_won: bool,
        settled_utc: str = "",
        now: datetime | None = None,
    ) -> dict[str, Any]:
        """盘中提前平仓单在对应窗口正式到期后，按真实到期胜负事后回填标准 Brier 分（不改变已落袋盈亏）。"""
        with FileLock(self.path.with_suffix(".lock")):
            self.state = _load_ledger_unlocked(self.path, initial_capital=self.initial_capital)
            ref_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
            updated = self._backfill_early_exit_brier_unlocked(
                market_id=str(market_id),
                outcome_yes_won=bool(outcome_yes_won),
                settled_utc=str(settled_utc or ""),
                ref_now=ref_now,
            )
            if not updated:
                return {"ok": False, "reason": f"未找到待回填 Brier 的提前平仓记录: {market_id}"}
            self.state["updated_utc"] = ref_now.isoformat(timespec="seconds")
            self._save_unlocked()
            first = updated[0]
            return {
                "ok": True,
                "market_id": first["market_id"],
                "expiry_outcome_won": first["expiry_outcome_won"],
                "model_brier": first["model_brier"],
                "market_brier": first["market_brier"],
                "entry_cost_brier": first["entry_cost_brier"],
                "backfilled_count": len(updated),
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
        include_fees: bool = True,
        gas_per_leg_usd: float = DEFAULT_POLYGON_GAS_USD,
    ) -> dict[str, Any]:
        """原子写入多腿组合结构性套利篮子（所有腿同进同退，扣除双边费率/滑点/Gas 且强制 locked_profit > 0）。"""
        if not arb_id or not isinstance(legs, list) or len(legs) < 2:
            return {"ok": False, "reason": "套利篮子至少需包含 2 条有效对冲腿"}
        units = float(bundle_units)
        payout_u = float(guaranteed_payout_per_unit)
        raw_slip = float(leg_slippage_bps)
        raw_extra = float(extra_leg_penalty_bps)
        raw_gas_leg = float(gas_per_leg_usd)
        if not (
            math.isfinite(units)
            and units > 0.0
            and math.isfinite(payout_u)
            and payout_u > 0.0
            and math.isfinite(raw_slip)
            and raw_slip >= 0.0
            and math.isfinite(raw_extra)
            and raw_extra >= 0.0
            and math.isfinite(raw_gas_leg)
            and raw_gas_leg >= 0.0
        ):
            return {"ok": False, "reason": "套利份额、保底兑付或摩擦成本参数无效"}

        ref_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        slip_mult = 1.0 + max(0.0, raw_slip) / 10000.0
        extra_legs = max(0, len(legs) - 3)
        legging_buffer_per_unit = extra_legs * (max(0.0, raw_extra) / 10000.0)

        norm_legs: list[dict[str, Any]] = []
        cost_per_unit = 0.0
        fee_per_unit = 0.0
        leg_end_dts: list[tuple[datetime, str]] = []
        for lg_item in legs:
            px = float(lg_item.get("ask_price") or 0.0)
            if not (math.isfinite(px) and 0.005 <= px <= 0.995):
                return {"ok": False, "reason": f"存在异常腿价格: {px}，原子回滚整篮建仓"}
            eff_px = min(0.995, px * slip_mult)
            leg_fee_rate = compute_taker_fee_rate(eff_px) if include_fees else 0.0
            leg_fee_u = eff_px * leg_fee_rate
            cost_per_unit += eff_px + leg_fee_u
            fee_per_unit += leg_fee_u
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
                "fee_rate": round(leg_fee_rate, 6),
                "shares": round(units, 4),
                "leg_cost_usd": round(units * (eff_px + leg_fee_u), 2),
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

        total_gas = round(len(norm_legs) * raw_gas_leg, 4) if include_fees else 0.0
        total_fee = round(units * fee_per_unit, 4)
        total_cost = round(units * cost_per_unit + total_gas, 2)
        min_payout = round(units * payout_u, 2)
        locked_profit = round(min_payout - total_cost, 2)
        if total_cost < 1.0:
            return {"ok": False, "reason": "套利篮子总本金过小 (< $1.00)"}
        if locked_profit <= 0.0:
            return {"ok": False, "reason": "扣除双边 Taker 费率、并发滑点与 Gas 后已无正锁利 (locked_profit <= 0)，拒绝建仓"}

        with FileLock(self.path.with_suffix(".lock")):
            self.state = _load_ledger_unlocked(self.path, initial_capital=self.initial_capital)
            baskets = self.state.setdefault("arb_baskets", [])
            if any(
                str(b.get("arb_id")) == str(arb_id)
                and str(b.get("status") or "OPEN") in {"OPEN", "PENDING_OFFICIAL_RESOLUTION"}
                for b in baskets
            ):
                return {"ok": False, "reason": "该组合套利篮子已持仓或待官方裁决，避免重复叠加"}
            if reject_previously_settled and any(
                str(b.get("arb_id")) == str(arb_id) for b in (self.state.get("settled_arb_baskets") or [])
            ):
                return {"ok": False, "reason": "该套利事件历史上已结算，拒绝重复刷单"}
            cash = float(self.state.get("cash_usd") or 0.0)
            if total_cost > cash:
                # 按可用现金等比例缩放套利份额（保持多腿完全对称配比）
                avail_for_units = cash * 0.995 - total_gas
                raw_units_cost = units * cost_per_unit
                scale = (avail_for_units / raw_units_cost) if (avail_for_units > 0.0 and raw_units_cost > 0.0) else 0.0
                if scale <= 0.05:
                    return {"ok": False, "reason": "预测资金池可用现金不足以覆盖多腿套利篮子"}
                units = round(units * scale, 4)
                for nl in norm_legs:
                    nl["shares"] = units
                    nl["leg_cost_usd"] = round(units * float(nl["ask_price"]) * (1.0 + float(nl.get("fee_rate") or 0.0)), 2)
                total_fee = round(units * fee_per_unit, 4)
                total_cost = round(units * cost_per_unit + total_gas, 2)
                min_payout = round(units * payout_u, 2)
                locked_profit = round(min_payout - total_cost, 2)
                if locked_profit <= 0.0:
                    return {"ok": False, "reason": "按可用现金缩放并扣除费率与 Gas 后已无正锁利，拒绝建仓"}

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
                "fee_usd": total_fee,
                "gas_usd": total_gas,
                "min_payout_usd": min_payout,
                "locked_profit_usd": locked_profit,
                "guaranteed_roi_pct": round((locked_profit / max(total_cost, 1e-6)) * 100.0, 2),
                "leg_slippage_bps": round(raw_slip, 1),
                "legs": norm_legs,
                "opened_utc": ts,
                **({"end_date": resolved_end_date} if resolved_end_date else {}),
            }
            baskets.append(rec)
            self.state["updated_utc"] = ts
            self._save_unlocked()
            return {"ok": True, "basket": rec, "ledger": self.state}

    def settle_expired_arb_baskets(
        self,
        *,
        now: datetime | None = None,
        official_payouts: Mapping[str, float] | None = None,
    ) -> list[dict[str, Any]]:
        """严禁无官方结果的盲结印钞：到期无已核验 official_payouts 时仅标 PENDING_OFFICIAL_RESOLUTION，绝不加回现金记盈。"""
        ref_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        ts = ref_now.isoformat(timespec="seconds")
        settled_out: list[dict[str, Any]] = []
        with FileLock(self.path.with_suffix(".lock")):
            self.state = _load_ledger_unlocked(self.path, initial_capital=self.initial_capital)
            baskets = list(self.state.get("arb_baskets") or [])
            if not baskets:
                return []
            remaining: list[dict[str, Any]] = []
            changed = False
            for b in baskets:
                st = str(b.get("status") or "OPEN")
                if st not in {"OPEN", "PENDING_OFFICIAL_RESOLUTION"}:
                    remaining.append(b)
                    continue
                aid = str(b.get("arb_id") or "")
                has_official = bool(
                    isinstance(official_payouts, Mapping)
                    and aid in official_payouts
                    and official_payouts[aid] is not None
                )
                end_dt = _parse_iso_utc(b.get("end_date"))
                if end_dt is None:
                    leg_dts = [
                        dt for dt in (_parse_iso_utc(lg.get("end_date")) for lg in (b.get("legs") or []))
                        if dt is not None
                    ]
                    if leg_dts and len(leg_dts) == len(b.get("legs") or []):
                        end_dt = max(leg_dts)
                is_expired = end_dt is not None and (ref_now - end_dt).total_seconds() >= 60.0

                if has_official:
                    raw_payout = float(official_payouts[aid])  # type: ignore[index]
                    if not (math.isfinite(raw_payout) and raw_payout >= 0.0):
                        if is_expired and st != "PENDING_OFFICIAL_RESOLUTION":
                            b["status"] = "PENDING_OFFICIAL_RESOLUTION"
                            b.setdefault("pending_since_utc", ts)
                            changed = True
                        remaining.append(b)
                        continue
                    cost_usd = round(float(b.get("cost_usd") or 0.0), 2)
                    payout_usd = round(raw_payout, 2)
                    pnl_usd = round(payout_usd - cost_usd, 2)
                    self.state["cash_usd"] = round(float(self.state.get("cash_usd") or 0.0) + payout_usd, 2)
                    self.state["realized_pnl_usd"] = round(float(self.state.get("realized_pnl_usd") or 0.0) + pnl_usd, 2)
                    closed_b = {
                        **b,
                        "status": "SETTLED",
                        "resolution_verified": True,
                        "payout_usd": payout_usd,
                        "pnl_usd": pnl_usd,
                        "settled_utc": ts,
                    }
                    self.state.setdefault("settled_arb_baskets", []).append(closed_b)
                    settled_out.append(closed_b)
                    changed = True
                    continue

                if is_expired:
                    if st != "PENDING_OFFICIAL_RESOLUTION":
                        b["status"] = "PENDING_OFFICIAL_RESOLUTION"
                        b.setdefault("pending_since_utc", ts)
                        changed = True
                remaining.append(b)
            if changed:
                self.state["arb_baskets"] = remaining
                self.state["updated_utc"] = ts
                self._save_unlocked()
        return settled_out

    def settle_market(
        self,
        *,
        market_id: str,
        outcome_yes_won: bool | None = None,
        payout_per_share: float | None = None,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        """当事件公布官方结算结果（含 VOID/50-50 作废平局）后，结算盈亏并更新 Brier Score 统计。"""
        is_void_5050 = False
        eff_pps: float | None = None
        if payout_per_share is not None:
            try:
                eff_pps = float(payout_per_share)
            except (TypeError, ValueError):
                return {"ok": False, "reason": f"非法 payout_per_share: {payout_per_share}"}
            if (not math.isfinite(eff_pps)) or eff_pps < 0.0 or eff_pps > 1.0:
                return {"ok": False, "reason": f"payout_per_share 超出 [0, 1]: {payout_per_share}"}
            if outcome_yes_won is None and abs(eff_pps - 0.5) <= 0.01:
                is_void_5050 = True
        elif outcome_yes_won is None:
            return {"ok": False, "reason": "必须提供 outcome_yes_won 或 payout_per_share"}

        with FileLock(self.path.with_suffix(".lock")):
            self.state = _load_ledger_unlocked(self.path, initial_capital=self.initial_capital)
            ref_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
            ts = ref_now.isoformat(timespec="seconds")
            positions = self.state.setdefault("positions", [])
            target_idx = next((i for i, p in enumerate(positions) if str(p.get("market_id")) == str(market_id)), None)
            if target_idx is None:
                # 即使原持仓已在到期前早退，官方二元结算公布时仍必须回填其待补 Brier 样本
                if outcome_yes_won is not None:
                    backfilled = self._backfill_early_exit_brier_unlocked(
                        market_id=str(market_id),
                        outcome_yes_won=bool(outcome_yes_won),
                        ref_now=ref_now,
                    )
                    if backfilled:
                        self.state["updated_utc"] = ts
                        self._save_unlocked()
                        first = backfilled[0]
                        return {
                            "ok": True,
                            "pnl_usd": 0.0,
                            "model_brier": first["model_brier"],
                            "market_brier": first["market_brier"],
                            "early_exit_brier_backfilled": len(backfilled),
                        }
                return {"ok": False, "reason": f"未找到市场 {market_id} 的活跃预测持仓"}
            pos = positions.pop(target_idx)

            shares_f = float(pos["shares"])
            stake_f = float(pos["stake_usd"])
            p_model = float(pos["calibrated_prob_side"])
            p_mid = float(pos.get("mid_market_prob_side") or pos["entry_prob"])
            p_entry = float(pos["entry_prob"])
            if not all(math.isfinite(v) for v in (shares_f, stake_f, p_model, p_mid, p_entry)):
                positions.insert(target_idx, pos)
                return {"ok": False, "reason": f"市场 {market_id} 持仓含非有限数值，拒绝结算"}

            side = str(pos["side"]).upper()
            if is_void_5050:
                side_won: bool | None = None
                y = round(eff_pps if eff_pps is not None else 0.5, 4)
                model_brier: float | None = None
                mkt_brier: float | None = None
                entry_cost_brier: float | None = None
                settlement_type = "VOID_50_50"
            elif eff_pps is not None and outcome_yes_won is None:
                side_won = None
                y = eff_pps if side == "YES" else (1.0 - eff_pps)
                model_brier = None
                mkt_brier = None
                entry_cost_brier = None
                settlement_type = "CUSTOM_PAYOUT"
            else:
                side_won = (side == "YES" and bool(outcome_yes_won)) or (side == "NO" and not bool(outcome_yes_won))
                y = 1.0 if side_won else 0.0
                model_brier = round((p_model - y) ** 2, 4)
                mkt_brier = round((p_mid - y) ** 2, 4)
                entry_cost_brier = round((p_entry - y) ** 2, 4)
                settlement_type = "BINARY_EXPIRY"

            payout = round(shares_f * y, 2)
            pnl = round(payout - stake_f, 2)

            self.state["cash_usd"] = round(float(self.state["cash_usd"]) + payout, 2)
            self.state["realized_pnl_usd"] = round(float(self.state.get("realized_pnl_usd") or 0.0) + pnl, 2)
            self.state.setdefault("settled", []).append({
                **pos,
                "settlement_type": settlement_type,
                "outcome_won": side_won,
                "expiry_outcome_won": side_won,
                "payout_usd": payout,
                "pnl_usd": pnl,
                "model_brier": model_brier,
                "market_brier": mkt_brier,
                "entry_cost_brier": entry_cost_brier,
                "settled_utc": ts,
                "brier_available_utc": ts,
            })
            backfilled = (
                self._backfill_early_exit_brier_unlocked(
                    market_id=str(market_id),
                    outcome_yes_won=bool(outcome_yes_won),
                    ref_now=ref_now,
                )
                if outcome_yes_won is not None
                else []
            )
            self.state["updated_utc"] = ts
            self._save_unlocked()
            return {
                "ok": True,
                "settlement_type": settlement_type,
                "payout_usd": payout,
                "pnl_usd": pnl,
                "model_brier": model_brier,
                "market_brier": mkt_brier,
                "early_exit_brier_backfilled": len(backfilled),
            }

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
            self.state = _load_ledger_unlocked(self.path, initial_capital=self.initial_capital)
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
            self._save_unlocked()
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
            self.state = _load_ledger_unlocked(self.path, initial_capital=self.initial_capital)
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
            self._save_unlocked()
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
