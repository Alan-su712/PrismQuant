"""独立预测市场模拟盘账本与 Brier Score 概率校准追踪引擎（物理隔离于美股与合约账本）。"""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta, timezone
from decimal import Decimal, DecimalException, ROUND_DOWN
from pathlib import Path
from typing import Any

from quant_system.engine.paper_validation import evidence_time
from quant_system.io_utils import FileLock, atomic_write_json
from quant_system.paths import PREDICTION_ARCHIVE_DIR, PREDICTION_PAPER_LEDGER_PATH
from quant_system.prediction.fee_model import (
    STRESS_COEFFICIENT, buy_from_asks, buy_with_budget, fee_assumption, per_share_fee, sell_to_bids, trade_fee_usd,
)

POLYMARKET_TAKER_FEE_COEFF = STRESS_COEFFICIENT
DEFAULT_POLYGON_GAS_USD = 0.02
EVENT_METADATA = (
    "event_cluster", "event_id", "cluster_id", "condition_id", "venue",
    "clob_token_yes", "clob_token_no",
    "research_only", "market_baseline_source", "has_real_orderbook", "book_received_ts", "book_ts", "book_verified",
    "event_verified", "observed_ts", "decision_ts", "price_close_ms", "price_received_ms", "price_source", "price_verified",
)

CRYPTO_HIGH_BETA_GROUP: frozenset[str] = frozenset({"BTC", "ETH", "SOL", "XRP"})
DEFAULT_CRYPTO_GROUP_SAME_SIDE_CAP_PCT = 0.06
DEFAULT_CRYPTO_TOTAL_EXPOSURE_CAP_PCT = 0.10
TOUCH_PAPER_EVENT_CAP = 0.20


def budget_cents(amount: float) -> float:
    """不得把报价预算、剩余现金或限额向上取整。"""
    return float((Decimal(str(amount)) * 100).to_integral_value(rounding=ROUND_DOWN) / 100)


def odds_budget(amount: float, price: float) -> float:
    return budget_cents(amount * (.60 if price > .74 else .78 if price > .70 else 1.))


def _entry_time(meta: dict[str, Any], now: datetime | None) -> datetime | None:
    """盘口晚于扫描起点时，入账不能早于收到盘口。无证明的旧模拟单只供诊断。"""
    wall = datetime.now(timezone.utc)
    start = now or wall
    if start.utcoffset() is None:
        return None
    stamp, received = meta.get("book_ts"), meta.get("book_received_ts")
    verified = meta.get("book_verified") is True
    meta["book_verified"] = False
    if received is None:
        return start if _can_trade(meta, start) else None
    from quant_system.prediction.calibration_engine import DEFAULT_MAX_BOOK_AGE_SEC

    if type(received) not in (int, float) or not 0 < received <= wall.timestamp():
        return None
    if stamp is not None and (type(stamp) not in (int, float) or not 0 < stamp <= received):
        return None
    opened = max(start, wall) if received > start.timestamp() else start
    meta["book_verified"] = bool(
        verified and stamp is not None and 0 <= wall.timestamp() - stamp <= DEFAULT_MAX_BOOK_AGE_SEC
        and 0 <= wall.timestamp() - start.timestamp() <= DEFAULT_MAX_BOOK_AGE_SEC
        and meta.get("venue") == "polymarket" and meta.get("book_source") == "CLOB_L2"
        and not meta.get("research_only") and meta.get("has_real_orderbook") is not False
        and meta.get("market_baseline_source") != "KLINE_PROXY"
    )
    return opened if _can_trade(meta, opened) else None


def _can_trade(rec: dict[str, Any], now: datetime) -> bool:
    """到期持仓继续占用资金，不能拿旧盘口改价或提前退出。"""
    try:
        if "opened_utc" in rec and now < evidence_time(rec["opened_utc"]):
            return False
        return "end_date" not in rec or now < evidence_time(rec["end_date"])
    except (TypeError, ValueError, OverflowError):
        return False


def _resolution_meta(
    rec: dict[str, Any], verdict: dict[str, Any] | None, won: bool | None, now: datetime,
) -> dict[str, Any] | None:
    """持锁后复核裁决与当前持仓的身份；手工输入不得带入官方来源。"""
    if verdict is None:
        return {"resolution_method": "MANUAL"}
    from quant_system.prediction.polymarket_client import _GammaReceipt

    if (type(verdict) is not _GammaReceipt or not verdict.unchanged()
            or verdict.get("closed") is not True or verdict.get("resolved") is not True
            or verdict.get("outcome_yes_won") is not won
            or rec.get("venue") != "polymarket"):
        return None
    if won is None:
        if verdict.get("is_void") is not True or verdict.get("payout_yes") != 0.5:
            return None
    elif (type(won) is not bool or verdict.get("is_void", False) is not False
          or type(verdict.get("payout_yes", 0)) not in (float, int)
          or verdict.get("payout_yes", float(won)) != float(won)):
        return None
    try:
        end = evidence_time(rec["end_date"])
        opened = evidence_time(rec["opened_utc"])
        if now < end + timedelta(seconds=12) or opened >= end:
            return None
        received = evidence_time(verdict["received_utc"])
        if not end <= received <= now:
            return None
        if "end_date" in verdict and evidence_time(verdict["end_date"]) != end:
            return None
        if "closed_utc" in verdict:
            earliest = opened
            # 固定 5/15 分钟涨跌场次在期末才具备终局价格，普通事件允许提前关盘。
            if (str(rec.get("outcome_yes")).lower(), str(rec.get("outcome_no")).lower()) == ("up", "down"):
                start_raw = rec.get("event_start_utc") or verdict.get("event_start_utc")
                if (rec.get("short_interval_sec") in (300, 900)
                        or start_raw and int((end - evidence_time(start_raw)).total_seconds()) in (300, 900)):
                    earliest = end
            if not earliest <= evidence_time(verdict["closed_utc"]) <= received:
                return None
        if "event_start_utc" in verdict:
            start = evidence_time(verdict["event_start_utc"])
            if start >= end or ("event_start_utc" in rec and evidence_time(rec["event_start_utc"]) != start):
                return None
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    meta = {"resolution_method": "POLYMARKET_GAMMA_OFFICIAL", "resolution_verified": True,
            "resolution_received_utc": received.astimezone(timezone.utc).isoformat()}
    for key in ("market_id", "event_id", "condition_id", "outcome_yes", "outcome_no"):
        value = verdict.get(key)
        if type(value) not in (str, int) or not str(value).strip():
            return None
        if type(rec.get(key)) not in (str, int) or str(rec[key]).strip() != str(value).strip():
            return None
    # 回包给出了代币，就必须能核实所购方向。相同的方向名称不能掩盖代币反转。
    if "clob_token_yes" in verdict or "clob_token_no" in verdict:
        if rec.get("side") not in ("YES", "NO"):
            return None
        bought = "clob_token_yes" if rec["side"] == "YES" else "clob_token_no"
        if bought not in rec and "clob_token_id" not in rec:
            return None
        for key in ("clob_token_yes", "clob_token_no", "clob_token_id"):
            expected = verdict.get(bought if key == "clob_token_id" else key)
            if not expected or (key in rec and (type(rec[key]) not in (str, int) or str(rec[key]).strip() != expected)):
                return None
    return meta


def compute_taker_fee_rate(prob: float) -> float:
    """兼容旧调用，返回固定压力系数下每份合约的模拟费用，单位美元。"""
    return per_share_fee(prob)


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
    entry_mode: str = "",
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
    req_stake = budget_cents(max(0.0, raw_req))
    if not sym:
        return {"ok": req_stake >= float(min_stake_usd), "adjusted_stake_usd": req_stake, "reason": "NO_UNDERLYING"}

    nav_raw = equity_usd if (equity_usd is not None and math.isfinite(float(equity_usd)) and float(equity_usd) > 0.0) else initial_capital
    nav = float(nav_raw)
    if not 0 < nav < math.inf:
        return {"ok": False, "adjusted_stake_usd": 0., "reason": "INVALID_NAV"}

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

    # 自动触价模拟单先在扫描执行时检查，再持锁核对。所有策略的已有持仓均占用额度。
    if entry_mode == "DERIBIT_SURFACE" and payoff_type in {"TOUCH_UP", "TOUCH_DOWN"}:
        cap_usd = budget_cents(nav * TOUCH_PAPER_EVENT_CAP)
        max_crypto_same_side_pct = 0.30
        max_crypto_total_pct = 0.40
    else:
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
    cap_beta_usd = budget_cents(nav * float(max_crypto_same_side_pct))
    # 经济 Beta 净同向与字面 YES/NO 净同侧取保守上界（防 ABOVE YES + DIP NO 方向互抵，也防跨币同侧事件拥挤）
    net_beta_same_usd = round(
        max(0.0, used_crypto_same_side_usd - used_crypto_opp_side_usd, used_crypto_lit_same_usd - used_crypto_lit_opp_usd),
        2,
    )
    cap_crypto_total_usd = budget_cents(nav * float(max_crypto_total_pct))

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
    em = str(rec.get("entry_mode") or "").strip().upper()
    # 旧版手工卡片沿用分析模型的名称。操作入口优先于分析标签和合约类型。
    manual = {"MANUAL", "MANUAL_EVENT", "MANUAL_EVENT_CARD"}
    if em in manual or raw in manual:
        return "MANUAL_EVENT"
    if raw and raw != "LEGACY_UNKNOWN":
        return raw
    if bool(rec.get("is_crypto_short")):
        return "LEGACY_5M"
    if rec.get("payoff_type") or rec.get("deribit_iv_pct") is not None:
        return "DERIBIT_SURFACE"
    if em in DIRECTIONAL_PILLARS or em in NON_DIRECTIONAL_PILLARS:
        return em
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
                pillar = infer_record_pillar(item)
                if pillar == "MANUAL_EVENT":
                    if cur_p and cur_p not in {"LEGACY_UNKNOWN", "MANUAL", "MANUAL_EVENT", "MANUAL_EVENT_CARD"}:
                        item.setdefault("analysis_pillar", cur_p)
                    item["strategy_pillar"] = pillar
                elif not cur_p or cur_p == "LEGACY_UNKNOWN":
                    item["strategy_pillar"] = pillar
                    item["strategy_pillar_inferred"] = True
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


class PredictionLedgerError(ValueError):
    """已有账本不可信，禁止按初始余额覆盖。"""


class _QuoteExpired(ValueError):
    """等待写入期间盘口或合约失效。"""


def _check_ledger_shape(raw: dict) -> None:
    if not isinstance(raw, dict) or raw.get("venue") != "polymarket_paper":
        raise PredictionLedgerError("预测模拟账本来源不明")
    for field in ("cash_usd", "initial_capital_usd", "equity_usd", "realized_pnl_usd", "unrealized_pnl_usd"):
        if field not in raw and field != "cash_usd":
            continue
        amount = raw.get(field)
        if (type(amount) not in (int, float) or not math.isfinite(amount)
                or field in ("cash_usd", "initial_capital_usd", "equity_usd") and amount < 0):
            raise PredictionLedgerError("预测模拟账本余额或金额不可核验")
    for field in ("positions", "settled", "arb_baskets", "settled_arb_baskets", "shadow_5m_open", "shadow_5m_settled"):
        rows = raw.get(field, None if field in ("positions", "settled") else [])
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise PredictionLedgerError("预测模拟账本记录格式无效")


def _load_ledger_unlocked(
    target: Path,
    *,
    initial_capital: float = 1000.0,
) -> dict[str, Any]:
    from quant_system.runtime_config import read_strict_settings_json

    try:
        raw = read_strict_settings_json(target)
        _check_ledger_shape(raw)
    except FileNotFoundError:
        return _default_pred_ledger(initial_capital=initial_capital)
    except (OSError, ValueError, OverflowError, RecursionError):
        raise PredictionLedgerError("预测模拟账本无法核验，已保留原文件") from None
    return backfill_ledger_pillars(raw)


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
            mkt_val = sh * cur_p - float(p.get("mtm_exit_cost_usd") or 0.)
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
            # 提前离场和作废兑付保留真实盈亏，不据此判断事件胜负。
            binary = [s for s in settled if s.get("settlement_type") == "BINARY_EXPIRY"]
            self.state["resolved_count"] = len(binary)
            self.state["win_count"] = sum(s.get("expiry_outcome_won") is True for s in binary)

    def _save_unlocked(self, *, commit_guard: Callable[[], None] | None = None) -> None:
        self._recompute()
        atomic_write_json(self.path, self.state, **({"before_replace": commit_guard} if commit_guard else {}))

    def _save_trade_unlocked(
        self, position: dict, *, book_ts: float | None, now: datetime | None,
        commit_guard: Callable[[], None] | None,
    ) -> bool:
        from quant_system.prediction.calibration_engine import DEFAULT_MAX_BOOK_AGE_SEC

        def validate():
            if commit_guard:
                commit_guard()
            # 先等待授权检查，再取时钟。文件占用引起的每次重试也要核验。
            current = now or datetime.now(timezone.utc)
            if (not _can_trade(position, current) or
                    book_ts is not None and not 0 <= current.timestamp() - book_ts <= DEFAULT_MAX_BOOK_AGE_SEC):
                raise _QuoteExpired

        try:
            self._save_unlocked(commit_guard=validate)
        except Exception as exc:
            self.state = _load_ledger_unlocked(self.path, initial_capital=self.initial_capital)
            if isinstance(exc, _QuoteExpired):
                return False
            raise
        return True

    def save(self) -> None:
        with FileLock(self.path.with_suffix(".lock")):
            _load_ledger_unlocked(self.path, initial_capital=self.initial_capital)
            _check_ledger_shape(self.state)
            self._save_unlocked()

    def reset(self, *, initial_capital: float | None = None, now: datetime | None = None) -> dict[str, Any]:
        """将预测模拟账本重置为纯净起始状态（清空活跃持仓、历史结算、套利篮子与旧 Brier 统计）。"""
        cap = round(max(20.0, min(1_000_000.0, float(initial_capital or self.initial_capital or 1000.0))), 2)
        ref_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat(timespec="seconds")
        with FileLock(self.path.with_suffix(".lock")):
            _load_ledger_unlocked(self.path, initial_capital=self.initial_capital)
            self.initial_capital = cap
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
        execution_book: dict[str, Any] | None = None,
        expected_ledger: dict[str, Any] | None = None,
        entry_limits: tuple[float, float, float, float] | None = None,
        unscaled_stake: float | None = None,
        commit_guard: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        s = str(side or "").strip().upper()
        if s in {"BET_YES", "YES"}:
            s = "YES"
        elif s in {"BET_NO", "NO"}:
            s = "NO"
        else:
            return {"ok": False, "reason": f"非法预测方向: {side}"}

        values = (entry_prob, stake_usd, calibrated_prob_side, gas_usd)
        if (not all(type(v) in (int, float) and -math.inf < v < math.inf for v in values)
                or not 0 < entry_prob < 1 or not 0 < calibrated_prob_side < 1 or stake_usd <= 0 or gas_usd < 0):
            return {"ok": False, "reason": "模拟金额、概率或费用无效"}
        raw_prob, raw_stake, raw_cal, raw_gas = values

        meta = dict(extra_meta) if isinstance(extra_meta, dict) else {}
        explicit_sym = str(meta.get("underlying_symbol") or "").strip()
        inferred_sym = infer_underlying_symbol(str(question or ""), explicit_sym)
        end_date_val = meta.get("end_date")

        with FileLock(self.path.with_suffix(".lock")):
            self.state = _load_ledger_unlocked(self.path, initial_capital=self.initial_capital)
            if expected_ledger is not None and self.state != expected_ledger:
                return {"ok": False, "ledger_changed": True, "reason": "评估后账本已变化，需重新核算风险"}
            prob = raw_prob
            stake = budget_cents(raw_stake)
            if stake <= 0.5:
                return {"ok": False, "reason": "凯利建议下注额过低（<= $0.50），跳过建仓"}
            cash = float(self.state.get("cash_usd") or 0.0)
            if stake > cash:
                stake = budget_cents(cash)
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
            init_cap = float(self.state.get("initial_capital_usd", self.initial_capital))
            cur_equity = float(self.state.get("equity_usd", init_cap))
            if not 0 < cur_equity < math.inf:
                return {"ok": False, "reason": "当前净值无效，拒绝加仓"}
            cap_res = check_correlated_exposure_cap(
                positions,
                entry_mode=meta.get("entry_mode", ""),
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
            stake_after_cap = stake
            if stake <= 0.5:
                return {
                    "ok": False,
                    "reason": str(cap_res.get("reason") or "CORRELATED_EXPOSURE_CAP"),
                    "correlation_guard": cap_res,
                }

            # 先完成现金与相关性缩量，再用实际预算重放逐档成交。
            ref_now = _entry_time(meta, now)
            if ref_now is None:
                return {"ok": False, "reason": "盘口时点无效或入场时市场已到期"}
            short = meta.get("entry_mode") == "AUTO_PILOT"
            eff_gas_usd = raw_gas if include_fees else 0.0
            execution = {}
            if execution_book is None:
                if short or meta.get("entry_mode") == "DERIBIT_SURFACE":
                    return {"ok": False, "reason": "自动模拟委托缺少实际方向的原始盘口"}
                priced = buy_with_budget(stake, prob, eff_gas_usd, include_fees)
                if not priced:
                    return {"ok": False, "reason": "扣除模拟费用后预算不足，拒绝建仓"}
                shares, fee_usd, net_stake_usd = priced
            else:
                from quant_system.prediction.crypto_short_pricer import verified_short_entry
                from quant_system.prediction.polymarket_client import snapshot_book, visible_book

                token = meta.get("clob_token_" + s.lower())
                condition = meta.get("condition_id")
                book = snapshot_book(visible_book(execution_book, token, condition, ref_now))
                if (not book or not book["bids"] or not book["asks"] or not token or not condition
                        or meta.get("clob_token_id") != token or book.get("token_id") != token
                        or book.get("market") != condition or meta.get("book_source") != "CLOB_L2"
                        or any(book.get(k) != meta.get(k) for k in ("book_ts", "book_received_ts"))
                        or short and (entry_limits is None or type(unscaled_stake) not in (float, int)
                                      or not 0 < unscaled_stake < math.inf or not book["book_verified"]
                                      or not verified_short_entry(meta, ref_now.timestamp()))):
                    return {"ok": False, "reason": "来源、标的、时间或所选方向与盘口不符"}
                execution_fill = buy_from_asks(stake, book["asks"], eff_gas_usd, include_fees)
                if short and execution_fill:
                    # 跨越高价阈值后只能继续缩量。重算后即使回到便宜档位也不恢复预算。
                    reduced = min(odds_budget(unscaled_stake, execution_fill["vwap_price"]), budget_cents(init_cap * .04))
                    if reduced < stake:
                        stake = reduced
                        execution_fill = buy_from_asks(stake, book["asks"], eff_gas_usd, include_fees)
                    if stake < 2.:
                        return {"ok": False, "reason": "最终额度低于最小模拟金额"}
                if not execution_fill or execution_fill["slippage_bps"] > 250:
                    return {"ok": False, "reason": "最终金额对应的模拟深度不足或滑点超限"}
                shares, fee_usd = execution_fill["shares"], execution_fill["fee_usd"]
                net_stake_usd, prob = execution_fill["net_stake_usd"], execution_fill["vwap_price"]
                net_edge = (raw_cal - prob - (fee_usd + eff_gas_usd) / shares) * 100.
                if short:
                    lo, hi, floor, high_floor = entry_limits
                    if (not lo <= prob <= hi or not net_edge >= (high_floor if prob > .70 else floor)):
                        return {"ok": False, "reason": "最终金额扣费后的优势或价格不达标"}
                elif meta.get("entry_mode") == "DERIBIT_SURFACE" and (stake != raw_stake or prob != raw_prob):
                    return {"ok": False, "reason": "持锁后金额或价格已变化，请重新评估期权门槛"}
                meta["entry_slippage_bps"] = execution_fill["slippage_bps"]
                meta["mid_market_prob_side"] = (book["best_bid"] + book["best_ask"]) / 2
                execution = {
                    "execution_verified": book["book_verified"] and meta["book_verified"] and include_fees,
                    "execution_side": s, "execution_stake_usd": stake, "execution_price": prob,
                    "net_edge_pct": net_edge,
                }
            if not (shares > 0 and fee_usd >= 0 and 0 < net_stake_usd <= stake
                    and sum(Decimal(str(x)) for x in (net_stake_usd, fee_usd, eff_gas_usd)) <= Decimal(str(stake))):
                return {"ok": False, "reason": "模拟成交费用或份额超出预算"}

            ts = ref_now.astimezone(timezone.utc).isoformat()
            self.state["cash_usd"] = round(cash - stake, 2)
            rec: dict[str, Any] = {
                "market_id": str(market_id),
                "question": str(question)[:160],
                "side": s,
                "entry_prob": round(prob, 4),
                "current_prob": round(prob, 4),
                "calibrated_prob_side": round(raw_cal, 4),
                "raw_model_prob_side": round(raw_cal, 4),
                "mid_market_prob_side": round(prob, 4),
                "stake_usd": stake,
                **fee_assumption(include_fees),
                "fee_rate": fee_usd / net_stake_usd,
                "fee_per_share_usd": fee_usd / shares,
                "fee_usd": fee_usd,
                "gas_usd": eff_gas_usd,
                "net_stake_usd": net_stake_usd,
                "shares": shares,
                "opened_utc": ts,
                **execution,
            }
            if stake_after_cap < req_before_cap:
                rec["correlation_scaled_from_usd"] = req_before_cap
                rec["correlation_guard_reason"] = str(cap_res.get("reason") or "")
            if inferred_sym:
                rec["underlying_symbol"] = inferred_sym
            if meta:
                for prob_k in ("raw_model_prob_side", "mid_market_prob_side"):
                    if prob_k in meta and meta[prob_k] is not None:
                        try:
                            pv = float(meta[prob_k])
                            if math.isfinite(pv) and 0 < pv < 1:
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
                    *EVENT_METADATA,
                    "short_interval_sec",
                    "clob_token_id",
                    "book_source",
                    "entry_slippage_bps",
                    "entry_mode",
                    "strategy_pillar",
                    "analysis_pillar",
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
            if not self._save_trade_unlocked(
                rec, book_ts=book.get("book_ts") if execution_book is not None else None,
                now=ref_now if now is not None else None, commit_guard=commit_guard,
            ):
                return {"ok": False, "reason": "落盘前盘口或合约已失效，未建仓"}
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
            ref_now = now or datetime.now(timezone.utc)
            self.state = _load_ledger_unlocked(self.path, initial_capital=self.initial_capital)
            positions = self.state.get("positions") or []
            changed = False
            for pos in positions:
                mid = str(pos.get("market_id") or "")
                q = quote_map.get(mid)
                if not isinstance(q, dict) or not _can_trade(pos, ref_now):
                    continue
                if (pos.get("clob_token_id") or "book_ts" in q) and (
                    "book_ts" not in q or any(q.get(k) != pos.get(k) for k in (
                        "opened_utc", "condition_id", "clob_token_id", "shares",
                    ))
                ):
                    continue
                if "book_ts" in q:
                    from quant_system.prediction.calibration_engine import DEFAULT_MAX_BOOK_AGE_SEC

                    stamp = q["book_ts"]
                    if type(stamp) not in (float, int) or not 0 <= ref_now.timestamp() - stamp <= DEFAULT_MAX_BOOK_AGE_SEC:
                        continue
                side = str(pos.get("side") or "YES").upper()
                new_p = q.get("exit_prob_yes" if side == "YES" else "exit_prob_no")
                if new_p is None:
                    new_p = q.get("current_prob")
                if new_p is not None:
                    try:
                        val = float(new_p)
                        cost = q.get("exit_cost_usd", 0.)
                        if (math.isfinite(val) and 0.01 <= val <= 0.99
                                and type(cost) in (int, float) and 0 <= cost < math.inf):
                            pos["current_prob"] = val if cost else round(val, 4)
                            if cost:
                                pos["mtm_exit_cost_usd"] = cost
                            else:
                                pos.pop("mtm_exit_cost_usd", None)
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
                self.state["updated_utc"] = ref_now.astimezone(timezone.utc).isoformat()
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
        expected_position: dict[str, Any] | None = None,
        execution_fill: dict[str, Any] | None = None,
        commit_guard: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        """提前模拟平仓，按已成交份额扣估算手续费和固定成本，允许到期后回填评分。"""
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
            matches = [i for i, p in enumerate(positions) if str(p.get("market_id")) == str(market_id)]
            if expected_position is not None and len(matches) != 1:
                return {"ok": False, "position_changed": True, "reason": "报价后持仓已消失或不唯一，请重新核对"}
            if not matches:
                return {"ok": False, "reason": f"未找到市场 {market_id} 的活跃预测持仓"}
            target_idx = matches[0]
            if expected_position is not None:
                current = positions[target_idx]
                if type(current.get("shares")) not in (int, float) or any(current.get(k) != expected_position.get(k) for k in (
                    "venue", "market_id", "condition_id", "event_id", "clob_token_id",
                    "clob_token_yes", "clob_token_no", "side", "opened_utc", "end_date", "shares", "stake_usd",
                )):
                    return {"ok": False, "position_changed": True, "reason": "报价后持仓已变化，请重新获取盘口"}
            ref_now = now or datetime.now(timezone.utc)
            if not _can_trade(positions[target_idx], ref_now):
                return {"ok": False, "reason": "已到期或到期时间无效，等待正式裁决"}
            pos = positions[target_idx]
            ts = ref_now.astimezone(timezone.utc).isoformat()

            ex_p = round(raw_exit, 4)
            eff_exit_p = raw_exit * (1.0 - raw_slip / 10000.0)
            shares = float(pos.get("shares") or 0.0)
            stake = float(pos.get("stake_usd") or 0.0)
            if not 0 < eff_exit_p <= raw_exit or not 0 < shares < math.inf:
                return {"ok": False, "reason": "平仓成交价或持有份额无效"}
            gross_proceeds = shares * eff_exit_p
            exit_gas_usd = raw_gas if include_fees else 0.0
            if execution_fill is None:
                exit_fee_usd = trade_fee_usd(shares, eff_exit_p) if include_fees else 0.0
            else:
                # 来源与时点由退出入口核验。账本独立复核持仓及每档成本，不保存档位。
                levels = execution_fill.get("_levels") if isinstance(execution_fill, dict) else None
                checked = sell_to_bids(shares, levels, include_fees)
                if checked and "book_ts" in execution_fill:
                    from quant_system.prediction.calibration_engine import DEFAULT_MAX_BOOK_AGE_SEC

                    stamp = execution_fill["book_ts"]
                    if type(stamp) not in (int, float) or not 0 <= ref_now.timestamp() - stamp <= DEFAULT_MAX_BOOK_AGE_SEC:
                        return {"ok": False, "reason": "等待账本期间平仓盘口已失效"}
                if (not checked or expected_position is None or book_source != "CLOB_L2"
                        or any(execution_fill.get(k) != v for k, v in checked.items())
                        or checked["slippage_bps"] != raw_slip or not math.isclose(checked["vwap_price"], eff_exit_p)):
                    return {"ok": False, "reason": "逐档成交与平仓份额、价格或费用不符"}
                exit_fee_usd = checked["fee_usd"]
                gross_proceeds = checked["net_stake_usd"]
                eff_exit_p = checked["vwap_price"]
            # 微小持仓的卖出金额可能不足以抵扣固定成本，不能抹掉额外支出。
            net_proceeds = gross_proceeds - exit_fee_usd - exit_gas_usd
            if float(self.state["cash_usd"]) + net_proceeds < 0:
                return {"ok": False, "reason": "模拟现金不足以覆盖出场成本"}
            positions.pop(target_idx)
            proceeds = round(net_proceeds, 2)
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
                "exit_fee_source": "SIMULATED_STRESS" if include_fees else "SIMULATED_NO_FEES",
                "exit_fee_verified": False,
                "exit_fee_rate": exit_fee_usd / gross_proceeds,
                "exit_fee_per_share_usd": exit_fee_usd / shares,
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
            if not self._save_trade_unlocked(
                pos, book_ts=execution_fill.get("book_ts") if execution_fill is not None else None,
                now=now, commit_guard=commit_guard,
            ):
                return {"ok": False, "reason": "落盘前盘口或合约已失效，未平仓"}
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
        outcome_yes_won: bool | None,
        settled_utc: str = "",
        ref_now: datetime,
        verdict: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        """无锁内部助手：回填同一 market_id 所有尚未回填 Brier 的 EARLY_EXIT 记录。"""
        settled = self.state.setdefault("settled", [])
        ts = ref_now.isoformat()
        updated: list[dict[str, Any]] = []
        for rec in settled:
            if not isinstance(rec, dict):
                continue
            if str(rec.get("market_id") or "") != str(market_id):
                continue
            if str(rec.get("settlement_type") or "") != "EARLY_EXIT":
                continue
            if rec.get("resolution_void") or (rec.get("model_brier") is not None and rec.get("market_brier") is not None):
                continue
            if settled_utc and str(rec.get("settled_utc") or "") != str(settled_utc):
                continue
            meta = _resolution_meta(rec, verdict, outcome_yes_won, ref_now)
            if meta is None:
                continue
            if outcome_yes_won is None:
                if verdict is None:
                    continue
                rec.update(meta, resolution_void=True, pending_brier_backfill=False)
                updated.append({"market_id": str(market_id), "expiry_outcome_won": None,
                                "model_brier": None, "market_brier": None, "entry_cost_brier": None})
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
            rec["brier_available_utc"] = avail_dt.isoformat()
            rec.update(meta)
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
        outcome_yes_won: bool | None,
        settled_utc: str = "",
        now: datetime | None = None,
        verdict: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """盘中提前平仓单在对应窗口正式到期后，按真实到期胜负事后回填标准 Brier 分（不改变已落袋盈亏）。"""
        with FileLock(self.path.with_suffix(".lock")):
            self.state = _load_ledger_unlocked(self.path, initial_capital=self.initial_capital)
            ref_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
            updated = self._backfill_early_exit_brier_unlocked(
                market_id=str(market_id),
                outcome_yes_won=outcome_yes_won,
                settled_utc=str(settled_utc or ""),
                ref_now=ref_now,
                verdict=verdict,
            )
            if not updated:
                return {"ok": False, "reason": f"未找到待回填 Brier 的提前平仓记录: {market_id}"}
            self.state["updated_utc"] = ref_now.isoformat()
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
        budget_usd: float | None = None,
        source_scan: dict | None = None,
        commit_guard: Callable[[], None] | None = None,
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
        if arb_type not in ("COMPLETE_SET_YES", "COMPLETE_SET_NO") or not all(isinstance(leg, dict) for leg in legs):
            return {"ok": False, "reason": "仅支持方向一致的完备集模拟"}
        side = arb_type.removeprefix("COMPLETE_SET_")
        market_ids = {str(leg.get("market_id") or "").strip() for leg in legs}
        event_ids = {str(leg.get("event_id") or "").strip() for leg in legs}
        if ("" in market_ids or len(market_ids) != len(legs) or len(event_ids) != 1
                or type(guaranteed_payout_per_unit) not in (float, int)
                or guaranteed_payout_per_unit != (1 if side == "YES" else len(legs) - 1)):
            return {"ok": False, "reason": "组合有重复合约、跨事件或兑付份额不符"}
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
        leg_end_dts: list[tuple[datetime, str]] = []
        for lg_item in legs:
            # 旧手工合成样例不声称来自交易所。由扫描产生的盘口须通过含费预算及来源复核。
            if (lg_item.get("observe_only", False) is not False or lg_item.get("side", "YES") != side
                    or lg_item.get("book_source") != ("CLOB_L2" if budget_usd is not None else None)
                    or budget_usd is None and any(k in lg_item for k in ("book_received_ts", "book_ts", "token_id"))):
                return {"ok": False, "reason": "组合中存在只读、异向或来源未经复核的腿"}
            px = float(lg_item.get("ask_price") or 0.0)
            if not (math.isfinite(px) and 0.005 <= px <= 0.995):
                return {"ok": False, "reason": f"存在异常腿价格: {px}，原子回滚整篮建仓"}
            eff_px = min(0.995, px * slip_mult)
            cost_per_unit += eff_px + (per_share_fee(eff_px) if include_fees else 0)
            leg_end = str(lg_item.get("end_date") or "").strip()
            if leg_end:
                try:
                    leg_end_dts.append((evidence_time(leg_end), leg_end))
                except (TypeError, ValueError, OverflowError):
                    return {"ok": False, "reason": "组合子腿到期时间无效"}
            norm_legs.append({
                "market_id": str(lg_item.get("market_id") or ""),
                "label": str(lg_item.get("label") or "")[:120],
                "side": str(lg_item.get("side") or "YES").upper(),
                "ask_price": eff_px,
                "raw_ask_price": round(px, 4),
                "book_source": str(lg_item.get("book_source") or "SYNTHETIC"),
                **{k: lg_item[k] for k in ("venue", "event_id", "condition_id", "outcome_yes", "outcome_no",
                                            "clob_token_yes", "clob_token_no", "resolution_source")
                   if k in lg_item},
                **({"end_date": leg_end} if leg_end else {}),
            })

        cost_per_unit += legging_buffer_per_unit
        resolved_end_date = str(end_date or "").strip()
        try:
            resolved_end_dt = evidence_time(resolved_end_date) if resolved_end_date else None
        except (TypeError, ValueError, OverflowError):
            return {"ok": False, "reason": "组合到期时间无效"}
        if leg_end_dts:
            if resolved_end_dt is None:
                resolved_end_dt, resolved_end_date = leg_end_dts[0]
            if len(leg_end_dts) != len(legs) or any(dt != resolved_end_dt for dt, _ in leg_end_dts):
                return {"ok": False, "reason": "组合子腿到期时间缺失或不一致"}
        # 过期 / 临近到期硬拦截：绝不允许对已过期事件循环建仓刷模拟套利利润
        if resolved_end_dt is not None and (resolved_end_dt - ref_now).total_seconds() < float(min_seconds_to_expiry):
            return {"ok": False, "reason": "套利事件已过期或距离到期不足安全窗口，拒绝建仓"}

        total_gas = round(len(norm_legs) * raw_gas_leg, 4) if include_fees else 0.0
        if budget_usd is not None:
            # 路由传入含费总预算，每腿另留半个手续费最小单位，防四舍五入透支。
            if (type(budget_usd) not in (float, int) or not 5 <= budget_usd <= 200 or budget_usd <= total_gas
                    or not isinstance(source_scan, dict) or include_fees is not True):
                return {"ok": False, "reason": "组合总预算无效"}
            budget_usd = float(Decimal(str(budget_usd)).quantize(Decimal("0.01"), rounding=ROUND_DOWN))
            reserve = len(norm_legs) * .000005 if include_fees else 0.0
            units = min(units, (budget_usd - total_gas - reserve) / cost_per_unit)

        def _price_basket(qty: float) -> tuple[float, float]:
            # 初次试算与余额缩量使用同一份逐腿计费，不能再乘一次价格。
            for leg in norm_legs:
                px = leg["ask_price"]
                cost = qty * px
                fee = trade_fee_usd(qty, px) if include_fees else 0.0
                leg.update(shares=qty, fee_usd=fee, fee_per_share_usd=fee / qty,
                           fee_rate=fee / cost, leg_cost_usd=cost + fee)
            fees = round(math.fsum(leg["fee_usd"] for leg in norm_legs), 5)
            gross = math.fsum(leg["leg_cost_usd"] for leg in norm_legs)
            return fees, gross + qty * legging_buffer_per_unit + total_gas

        try:
            units = float(Decimal(str(units)).quantize(Decimal("0.0001"), rounding=ROUND_DOWN))
        except DecimalException:
            return {"ok": False, "reason": "组合份额超出计费精度"}
        if units <= 0:
            return {"ok": False, "reason": "组合份额不足最小精度"}
        total_fee, gross_cost = _price_basket(units)
        total_cost = round(gross_cost, 2)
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
            if gross_cost > cash:
                # 按可用现金等比例缩放套利份额（保持多腿完全对称配比）
                avail_for_units = cash * 0.995 - total_gas
                raw_units_cost = units * cost_per_unit
                scale = (avail_for_units / raw_units_cost) if (avail_for_units > 0.0 and raw_units_cost > 0.0) else 0.0
                if scale <= 0.05:
                    return {"ok": False, "reason": "预测资金池可用现金不足以覆盖多腿套利篮子"}
                units = float(Decimal(str(units * scale)).quantize(Decimal("0.0001"), rounding=ROUND_DOWN))
                if units <= 0:
                    return {"ok": False, "reason": "缩量后组合份额不足最小精度"}
                total_fee, gross_cost = _price_basket(units)
                total_cost = round(gross_cost, 2)
                min_payout = round(units * payout_u, 2)
                locked_profit = round(min_payout - total_cost, 2)
                if locked_profit <= 0.0 or gross_cost > cash:
                    return {"ok": False, "reason": "按可用现金缩放并扣除费率与 Gas 后已无正锁利，拒绝建仓"}

            if budget_usd is not None:
                if commit_guard is None:
                    return {"ok": False, "reason": "缺少组合模拟授权复核"}
                if max(gross_cost, total_cost) > budget_usd:
                    return {"ok": False, "reason": "组合含费总成本超出预算"}
                commit_guard()
                # 重取时刻，等待账本锁期间盘口可能过期。直接调用也必须核实原始档位与容量。
                from quant_system.prediction.combinatorial_arb import recheck_paper_arb

                ref_now = datetime.now(timezone.utc)
                fresh = recheck_paper_arb(source_scan, arb_id, budget_usd, ref_now)
                if (not fresh or fresh["legs"] != legs or fresh["arb_type"] != arb_type
                        or any(leg["asks"][0]["size"] < units for leg in fresh["legs"])):
                    return {"ok": False, "reason": "组合盘口已过期、身份不符或深度不足"}
                from quant_system.prediction.risk_gates import evaluate_risk_free_hurdle

                hurdle = evaluate_risk_free_hurdle(
                    net_profit_usd=locked_profit, capital_locked_usd=total_cost,
                    holding_days=(resolved_end_dt - ref_now).total_seconds() / 86400,
                    risk_free_apy_pct=fresh["paper_evidence"]["risk_free_apy_pct"], safety_margin_pct=1.5,
                )
                if not hurdle["passed"]:
                    return {"ok": False, "reason": "计入实际固定成本和手续费后，组合收益未达门槛"}
            ts = ref_now.isoformat()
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
                **fee_assumption(include_fees),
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
            try:
                self._save_unlocked(commit_guard=commit_guard)
            except Exception:
                self.state = _load_ledger_unlocked(self.path, initial_capital=self.initial_capital)
                raise
            return {"ok": True, "basket": rec, "ledger": self.state}

    @staticmethod
    def _basket_resolution(basket: dict, receipts: Any, now: datetime) -> dict | None:
        """逐腿核对同一事件的官方终局裁决。兑付额只能由实际持有份额推导。"""
        if not isinstance(receipts, Mapping):
            return None
        try:
            legs, units = basket["legs"], basket["bundle_units"]
            side = {"COMPLETE_SET_YES": "YES", "COMPLETE_SET_NO": "NO"}[basket["arb_type"]]
            end = evidence_time(basket["end_date"])
            if (len(legs) < 2 or len(receipts) != len(legs) or {leg["market_id"] for leg in legs} != set(receipts)
                    or type(units) not in (float, int) or not math.isfinite(units) or units <= 0
                    or len({leg["event_id"] for leg in legs}) != 1 or len({leg["condition_id"] for leg in legs}) != len(legs)
                    or len({leg[k] for leg in legs for k in ("clob_token_yes", "clob_token_no")}) != 2 * len(legs)
                    or len({leg["resolution_source"] for leg in legs}) != 1):
                return None
            winners = []
            received = []
            for leg in legs:
                receipt = receipts[leg["market_id"]]
                won = receipt["outcome_yes_won"]
                rec = {**leg, "opened_utc": basket["opened_utc"]}
                if (leg["side"] != side or leg["shares"] != units or evidence_time(leg["end_date"]) != end
                        or type(won) is not bool or _resolution_meta(rec, receipt, won, now) is None
                        or (leg["outcome_yes"], leg["outcome_no"]) != ("Yes", "No")
                        or evidence_time(receipt["end_date"]) != end
                        or receipt["clob_token_yes"] != leg["clob_token_yes"] or receipt["clob_token_no"] != leg["clob_token_no"]
                        or not leg["resolution_source"].strip() or receipt["resolution_source"] != leg["resolution_source"]
                        or receipt["payout_yes"] != float(won) or receipt["outcome_prices"] != [float(won), float(not won)]):
                    return None
                if won:
                    winners.append(leg["market_id"])
                received.append(evidence_time(receipt["received_utc"]))
            if len(winners) != 1:
                return None
            return {"resolution_method": "POLYMARKET_GAMMA_OFFICIAL", "resolution_verified": True,
                    "resolution_received_utc": max(received).isoformat(), "winner_market_id": winners[0],
                    "payout_usd": round(units * (1 if side == "YES" else len(legs) - 1), 2)}
        except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
            return None

    def settle_expired_arb_baskets(
        self,
        *,
        now: datetime | None = None,
        official_payouts: Mapping[str, Mapping[str, dict]] | None = None,
    ) -> list[dict[str, Any]]:
        """按组合号和市场号传入逐腿回执。缺失、冲突或旧版手工金额均保持待核验。"""
        if now is not None and now.utcoffset() is None:
            return []
        ref_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        ts = ref_now.isoformat()
        settled_out: list[dict[str, Any]] = []
        with FileLock(self.path.with_suffix(".lock")):
            self.state = _load_ledger_unlocked(self.path, initial_capital=self.initial_capital)
            baskets = list(self.state.get("arb_baskets") or [])
            if not baskets:
                return []
            counts = Counter(str(row.get("arb_id") or "").strip()
                             for group in (baskets, self.state.get("settled_arb_baskets", [])) for row in group)
            remaining: list[dict[str, Any]] = []
            changed = False
            for b in baskets:
                st = str(b.get("status") or "OPEN")
                if st not in {"OPEN", "PENDING_OFFICIAL_RESOLUTION"}:
                    remaining.append(b)
                    continue
                aid = str(b.get("arb_id") or "")
                if not aid or counts[aid] != 1:
                    remaining.append(b)
                    continue
                receipts = official_payouts.get(aid) if isinstance(official_payouts, Mapping) else None
                end_dt = _parse_iso_utc(b.get("end_date"))
                if end_dt is None:
                    leg_dts = [
                        dt for dt in (_parse_iso_utc(lg.get("end_date")) for lg in (b.get("legs") or []))
                        if dt is not None
                    ]
                    if leg_dts and len(leg_dts) == len(b.get("legs") or []):
                        end_dt = max(leg_dts)
                is_expired = end_dt is not None and (ref_now - end_dt).total_seconds() >= 60.0

                verified = self._basket_resolution(b, receipts, ref_now) if is_expired else None
                if verified:
                    cost_usd = round(float(b.get("cost_usd") or 0.0), 2)
                    payout_usd = verified["payout_usd"]
                    pnl_usd = round(payout_usd - cost_usd, 2)
                    self.state["cash_usd"] = round(float(self.state.get("cash_usd") or 0.0) + payout_usd, 2)
                    self.state["realized_pnl_usd"] = round(float(self.state.get("realized_pnl_usd") or 0.0) + pnl_usd, 2)
                    closed_b = {
                        **b, **verified,
                        "status": "SETTLED",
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
        verdict: dict[str, Any] | None = None,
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
            ts = ref_now.isoformat()
            positions = self.state.setdefault("positions", [])
            target_idx = next((i for i, p in enumerate(positions) if str(p.get("market_id")) == str(market_id)), None)
            if target_idx is None:
                # 即使原持仓已在到期前早退，官方二元结算公布时仍必须回填其待补 Brier 样本
                if outcome_yes_won is not None:
                    backfilled = self._backfill_early_exit_brier_unlocked(
                        market_id=str(market_id),
                        outcome_yes_won=bool(outcome_yes_won),
                        ref_now=ref_now,
                        verdict=verdict,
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
            meta = _resolution_meta(positions[target_idx], verdict, outcome_yes_won, ref_now)
            if meta is None or (verdict is not None and outcome_yes_won is None and eff_pps != 0.5):
                return {"ok": False, "reason": "裁决与当前持仓不符"}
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
                **meta,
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
                    verdict=verdict,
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
        meta = dict(extra_meta or {})
        with FileLock(self.path.with_suffix(".lock")):
            self.state = _load_ledger_unlocked(self.path, initial_capital=self.initial_capital)
            s_open = self.state.setdefault("shadow_5m_open", [])
            ref_now = _entry_time(meta, now)
            if ref_now is None:
                return {"ok": False, "reason": "影子盘口时点无效或记录时市场已到期"}
            ts = ref_now.astimezone(timezone.utc).isoformat()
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
            for mk_k in (*EVENT_METADATA, "underlying_symbol", "end_date", "event_start_utc",
                         "outcome_yes", "outcome_no", "short_interval_sec", "book_source"):
                if meta.get(mk_k) is not None:
                    rec[mk_k] = meta[mk_k]
            s_open.append(rec)
            self.state["updated_utc"] = ts
            self._save_unlocked()
            return {"ok": True, "shadow": rec}

    def settle_shadow_observation(
        self,
        *,
        market_id: str,
        outcome_yes_won: bool | None,
        now: datetime | None = None,
        verdict: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """按官方结果结算影子对照组并计算校准对照 Brier（不影响 cash_usd / realized_pnl_usd）。"""
        ref_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        ts = ref_now.isoformat()
        with FileLock(self.path.with_suffix(".lock")):
            self.state = _load_ledger_unlocked(self.path, initial_capital=self.initial_capital)
            s_open = self.state.setdefault("shadow_5m_open", [])
            idx = next((i for i, x in enumerate(s_open) if str(x.get("market_id") or "") == str(market_id)), None)
            if idx is None:
                return {"ok": False, "reason": "SHADOW_NOT_FOUND"}
            meta = _resolution_meta(s_open[idx], verdict, outcome_yes_won, ref_now)
            if meta is None or (outcome_yes_won is None and verdict is None):
                return {"ok": False, "reason": "裁决与当前影子记录不符"}
            pos = s_open.pop(idx)
            side = str(pos.get("side") or "YES").upper()
            side_won = (side == "YES") == outcome_yes_won if outcome_yes_won is not None else None
            y = 1.0 if side_won else 0.0
            p_m = float(pos.get("calibrated_prob_side") or 0.5)
            p_mkt = float(pos.get("mid_market_prob_side") or pos.get("entry_prob") or 0.5)
            closed = {
                **pos,
                **meta,
                "outcome_won": side_won,
                "resolution_void": side_won is None,
                "model_brier": round((p_m - y) ** 2, 4) if side_won is not None else None,
                "market_brier": round((p_mkt - y) ** 2, 4) if side_won is not None else None,
                "settled_utc": ts,
                "brier_available_utc": ts,
            }
            s_settled = self.state.setdefault("shadow_5m_settled", [])
            s_settled.append(closed)
            if len(s_settled) > 300:
                self.state["shadow_5m_settled"] = s_settled[-300:]
            self.state["updated_utc"] = ts
            self._save_unlocked()
            return {"ok": True, "shadow_settled": closed}


def verified_pillar_events(
    state: dict[str, Any], pillar: str, now: datetime,
) -> tuple[list[list[dict]], set[str]]:
    """沿用官方校准的可见时点、冲突检查和事件分组。相同成交反复出现时隔离整场。"""
    from quant_system.prediction.calibration_engine import _online_events

    if (state.get("venue", "polymarket_paper") != "polymarket_paper"
            or state.get("execution_mode", "paper") != "paper" or state.get("offline", False) is not False
            or state.get("provider", "polymarket") != "polymarket"):
        return [], set()
    groups, _, _ = _online_events(state, now, pillar)
    clean, duplicates = [], set()
    for group in groups:
        trades = {(str(r["market_id"]).strip(), evidence_time(r["opened_utc"]), r["side"]) for r in group}
        if len(trades) != len(group):
            duplicates.add(str(group[0]["event_id"]).strip())
        else:
            clean.append(group)
    return clean, duplicates


def _recorded_pnl(rows: list[dict]) -> float | None:
    amounts = [r.get("pnl_usd") for r in rows]
    try:
        if all(type(v) in (int, float) and math.isfinite(v) for v in amounts):
            return round(math.fsum(amounts), 2)
    except OverflowError:
        return None
    return None


def visible_strategy_pnl(
    rows: list[dict], confirmed: list[dict], now: datetime,
) -> tuple[float | None, float | None]:
    """返回同策略已实现净额和准入保守估计。未核验收益不抵亏损，提前止损照计。"""
    # 核验分组使用原账本行，不能让同编号的另一条记录借用核验结果。
    verified = {id(row) for row in confirmed}
    try:
        for row in rows:
            if not evidence_time(row["opened_utc"]) <= evidence_time(row["settled_utc"]) <= now:
                return None, None
            if "resolution_received_utc" in row and evidence_time(row["resolution_received_utc"]) > now:
                return None, None
            if any(type(row[k]) not in (int, float) or not math.isfinite(row[k])
                   for k in ("stake_usd", "payout_usd", "pnl_usd")):
                return None, None
            if row["stake_usd"] <= 0 or round(row["payout_usd"] - row["stake_usd"], 2) != row["pnl_usd"]:
                return None, None
    except (KeyError, TypeError, ValueError, OverflowError):
        return None, None
    return _recorded_pnl(rows), _recorded_pnl([r for r in rows if id(r) in verified or r["pnl_usd"] < 0])


def summarize_ledger_by_pillar(
    state: dict[str, Any] | None,
    *,
    risk_free_apy_pct: float = 4.5,
    slow_lp_state: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """按五大支柱物理隔离输出分账统计，确保套利/尾盘债息与方向性 Brier 互不污染。"""
    from quant_system.prediction.calibration_engine import compute_online_brier_guard

    st = state or {}
    now = datetime.now(timezone.utc)
    positions = [p for p in (st.get("positions") or []) if isinstance(p, dict)]
    settled = [s for s in (st.get("settled") or []) if isinstance(s, dict)]
    open_arbs = [b for b in (st.get("arb_baskets") or []) if isinstance(b, dict) and str(b.get("status") or "OPEN") == "OPEN"]
    settled_arbs = [b for b in (st.get("settled_arb_baskets") or []) if isinstance(b, dict)]
    shadow_open = [x for x in (st.get("shadow_5m_open") or []) if isinstance(x, dict)]
    shadow_settled = [x for x in (st.get("shadow_5m_settled") or []) if isinstance(x, dict)]

    # 1. A 组合逻辑套利
    arb_realized = _recorded_pnl(settled_arbs)
    arb_fulfill_rate = None
    if settled_arbs and arb_realized is not None:
        arb_fulfill_rate = round(100 * sum(b["pnl_usd"] > 0 for b in settled_arbs) / len(settled_arbs), 1)
    arb_open_stake = round(sum(float(b.get("cost_usd") or 0.0) for b in open_arbs), 2)

    # 2. B Deribit 期权曲面（影子对冲）
    der_open = [p for p in positions if infer_record_pillar(p) == "DERIBIT_SURFACE"]
    der_set = [s for s in settled if infer_record_pillar(s) == "DERIBIT_SURFACE"]
    events, duplicates = verified_pillar_events(st, "DERIBIT_SURFACE", now)
    confirmed = [r for group in events for r in group]
    der_pnl, conservative_pnl = visible_strategy_pnl(der_set, confirmed, now)

    def event_average(key: str) -> float | None:
        if not events:
            return None
        return math.fsum(math.fsum(r[key] for r in group) / len(group) for group in events) / len(events)

    der_brier = event_average("model_brier")
    baseline = event_average("market_brier")
    status = "TRACKING"
    if len(events) >= 20:
        guard = compute_online_brier_guard(st, as_of_utc=now, strategy_pillar="DERIBIT_SURFACE")
        passed = (not duplicates and (der_pnl or 0) > 0 and (conservative_pnl or 0) > 0
                  and der_brier < min(.21, baseline)
                  and not guard["circuit_breaker_tripped"])
        status = "PASS" if passed else "REVIEW"
    manual_open = [r for r in positions if infer_record_pillar(r) == "MANUAL_EVENT"]
    manual_set = [r for r in settled if infer_record_pillar(r) == "MANUAL_EVENT"]

    # 3. C 尾盘债息搬砖
    tc_open = [p for p in positions if infer_record_pillar(p) == "TAIL_CARRY"]
    tc_set = [s for s in settled if infer_record_pillar(s) == "TAIL_CARRY"]
    tc_pnl = _recorded_pnl(tc_set)
    tc_apys = [x["net_apy_pct"] for x in (tc_open + tc_set)
               if type(x.get("net_apy_pct")) in (int, float) and math.isfinite(x["net_apy_pct"])]
    tc_avg_apy = round(sum(tc_apys) / len(tc_apys), 2) if tc_apys else None

    # 4. D 慢盘 LP 做市 + Markout 毒流
    lp = dict(slow_lp_state or {})
    try:
        available = evidence_time(lp.get("updated_utc")) <= now
    except (TypeError, ValueError, OverflowError):
        available = False
    if (not available or lp.get("ok", True) is not True or lp.get("shadow_estimate_only") is not True
            or lp.get("venue") != "polymarket" or lp.get("execution_mode") != "paper"
            or type(lp.get("offline")) is not bool):
        lp = {}
    lp_pos = lp.get("positions") or {}
    lp_mk = lp.get("markout_summary") or {}
    # 状态文件含空仓挂单，缓存只保留库存汇总。
    lp_open_cnt = (sum(bool(float(p.get("shares") or 0)) for p in lp_pos.values() if isinstance(p, dict))
                   if isinstance(lp_pos, dict) and lp_pos else int(lp.get("inventory_count") or 0))
    # 慢盘仅模拟穿透和返佣，点差盈亏包含库存盯市。成交笔数也不能当作已结算场次。
    lp_spread = float(lp.get("pure_spread_pnl_usd") or 0.0)
    lp_rewards = float(lp.get("lp_rewards_accrued_usd", lp.get("total_rewards_usd")) or 0.0)
    lp_estimate = float(lp["total_pnl_usd"]) if lp.get("total_pnl_usd") is not None else lp_spread + lp_rewards

    # 5. E 5m/15m 影子对照组（合并历史 LEGACY_5M 与零资金 SHADOW_5M）
    leg_open = [p for p in positions if infer_record_pillar(p) == "LEGACY_5M"]
    leg_set = [s for s in settled if infer_record_pillar(s) == "LEGACY_5M"]
    leg_pnl = _recorded_pnl(leg_set)
    sh_brier_rows = [s for s in (shadow_settled + leg_set)
                     if all(type(s.get(k)) in (int, float) and 0 <= s[k] <= 1 for k in ("model_brier", "market_brier"))]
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
                "metric_label_cn": "历史正收益占比（仅观察）",
                "metric_value": f"{arb_fulfill_rate:.1f}%" if arb_fulfill_rate is not None else "--",
                # 既有组合账本未持久化逐腿裁决回执，不能凭净收益重建准入证明。
                "gate_status": "TRACKING",
                "diagnostic_only": True,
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
                "reported_pnl_usd": der_pnl,
                "conservative_gate_pnl_usd": conservative_pnl,
                "verified_expiry_pnl_usd": _recorded_pnl(confirmed),
                "verified_event_count": len(events),
                "diagnostic_count": len(der_set) - len(confirmed),
                "model_brier": round(der_brier, 4) if events else None,
                "market_brier": round(baseline, 4) if events else None,
                "metric_label_cn": f"已核验独立事件 {len(events)} 场 · Brier",
                "metric_value": f"{der_brier:.4f}" if der_brier is not None else "--",
                "gate_status": status,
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
                "metric_label_cn": f"预估净年化（仅观察）与基准 {float(risk_free_apy_pct):.1f}%",
                "metric_value": f"{tc_avg_apy:.1f}%" if tc_avg_apy is not None else "--",
                "gate_status": "TRACKING",
                "diagnostic_only": True,
            },
            {
                "id": "SLOW_LP_MAKER",
                "title_cn": "D · 慢盘 LP 做市 (Markout)",
                "title_en": "D · Slow LP Maker (Markout)",
                "role": "MARKET_MAKING",
                "open_count": lp_open_cnt,
                "settled_count": 0,
                "open_stake_usd": round(float(lp.get("inventory_notional_usd") or 0.0), 2),
                "realized_pnl_usd": 0.0,
                "shadow_estimate_only": True,
                "estimate_available": bool(lp),
                "simulated_fills": int(lp.get("total_fills") or 0),
                "estimated_spread_pnl_usd": round(lp_spread, 4),
                "estimated_rewards_usd": round(lp_rewards, 6),
                "estimated_total_pnl_usd": round(lp_estimate, 4),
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
            *([{
                "id": "MANUAL_EVENT", "title_cn": "手工事件卡片", "role": "MANUAL_EVENT",
                "open_count": len(manual_open), "settled_count": len(manual_set),
                "open_stake_usd": round(sum(float(p.get("stake_usd") or 0.0) for p in manual_open), 2),
                "realized_pnl_usd": _recorded_pnl(manual_set),
                "metric_label_cn": "独立记账，不计入自动策略", "metric_value": "--",
                "gate_status": "MANUAL_ONLY", "diagnostic_only": True,
            }] if manual_open or manual_set else []),
        ],
    }
