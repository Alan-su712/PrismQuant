"""3 个月（90 日历天 / 60 交易日）模拟盘运行验收：日历日数、交易日数、零崩溃、账本成交复算、交易日心跳。"""

from __future__ import annotations

import hashlib
import json
import math
import re
import threading
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from quant_system.calendar import ET, is_regular_session, is_trading_day
from quant_system.config import DEFAULT_STRATEGY_MODE
from quant_system.config_defaults import VENUE_PRESETS
from quant_system.io_utils import atomic_write_json
from quant_system.paths import LOGS_DIR, PAPER_LEDGER_PATH, PAPER_VALIDATION_PATH, RUNTIME

DEFAULT_MIN_CALENDAR_DAYS: int = 90
DEFAULT_MIN_TRADING_DAYS: int = 60

_PROGRESS_CACHE_LOCK = threading.Lock()
_PROGRESS_CACHE: dict[tuple, dict] = {}
MANUAL_STRATEGY = "manual_terminal"


def paper_scope(venue: str, strategy_mode: str) -> dict[str, str]:
    """渠道由执行端确定。市场由渠道推导，不能从报告反推。"""
    if venue not in VENUE_PRESETS or not strategy_mode:
        raise ValueError("模拟盘渠道或策略无效")
    return {"venue": venue, "market": VENUE_PRESETS[venue]["market_track"], "strategy_mode": strategy_mode}


def paper_paths(venue: str, strategy_mode: str, terminal_dir: Path | None = None) -> tuple[Path, Path, Path]:
    if strategy_mode == MANUAL_STRATEGY:
        root = terminal_dir or RUNTIME / "trading_terminal"
        if venue == "binance":
            return root / "spot_logs", root / "crypto_paper_ledger.json", root / "spot_validation.json"
        return root / "logs", root / "tradfi_paper_ledger.json", root / "paper_validation.json"
    if paper_scope(venue, strategy_mode)["market"] == "crypto_spot":
        root = PAPER_LEDGER_PATH.parents[1] / f"crypto_{venue}"
        return root / "logs", root / "paper" / "ledger.json", root / "paper_validation.json"
    return LOGS_DIR, PAPER_LEDGER_PATH, PAPER_VALIDATION_PATH


def _clone_progress(entry: dict) -> dict:
    copied = dict(entry)
    copied["reasons"] = list(entry.get("reasons") or [])
    return copied


def _number(value: object) -> float:
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError("数值无效")
    return float(value)


def evidence_time(raw: str) -> datetime:
    """只接受日志和验收报告写出的带时区时间，拒绝自动进位的非法偏移量。"""
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)", raw):
        raise ValueError("验收时间格式无效")
    return datetime.fromisoformat(raw.replace("Z", "+00:00"))


def _check_ledger(ledger: dict, now: datetime) -> list[str]:
    updated = evidence_time(ledger["updated_at"])
    if updated > now or any(evidence_time(o["created_at"]) > updated for o in ledger.get("open_orders", [])):
        raise ValueError("模拟账本或挂单时间无效")
    """按模拟经纪模块的六位精度重算，四位显示金额只作交叉检查。"""
    cash = _number(ledger["initial_capital"])
    charges = [_number(ledger.get(k, 0)) for k in ("margin_interest_paid", "fees_paid")]
    if cash <= 0 or min(charges) < 0 or not isinstance(ledger["fills"], list):
        raise ValueError("模拟账本字段无效")
    positions: dict[str, float] = {}
    fees = 0.0
    previous = None
    for fill in ledger["fills"]:
        stamp = evidence_time(fill["timestamp"])
        if stamp > updated or (previous and stamp < previous):
            raise ValueError("模拟成交时间无效")
        previous = stamp
        sym = fill["symbol"].strip().upper()
        side = fill["side"].upper()
        qty, price = _number(fill["quantity"]), _number(fill["price"])
        if not sym or side not in {"BUY", "SELL"} or min(qty, price) <= 0 or qty != round(qty, 6):
            raise ValueError("模拟成交字段无效")
        amount = _number(round(qty * price, 6))
        fee = _number(fill.get("fee", 0))
        if fee < 0:
            raise ValueError("模拟成交费用无效")
        fees = round(fees + fee, 6)
        if "notional" in fill and _number(fill["notional"]) != round(amount, 4):
            raise ValueError("模拟成交金额不一致")
        sign = 1 if side == "BUY" else -1
        cash = round(cash - sign * amount, 6)
        left = round(positions.get(sym, 0.0) + sign * qty, 6)
        if left < 0:
            raise ValueError("模拟成交卖出超出持仓")
        if side == "SELL" and left == 0:
            positions.pop(sym)
        else:
            positions[sym] = left
    actual = {s.strip().upper(): _number(p["quantity"]) for s, p in ledger["positions"].items()}
    if any("avg_price" in p and _number(p["avg_price"]) <= 0 for p in ledger["positions"].values()):
        raise ValueError("持仓均价无效")
    reasons = []
    if fees != charges[1]:
        reasons.append("模拟账本手续费复算不一致")
    if _number(round(cash - sum(charges), 6)) != _number(ledger["cash"]):
        reasons.append("模拟账本现金复算不一致")
    if len(actual) != len(ledger["positions"]) or actual != positions:
        reasons.append("模拟账本持仓与成交复算不一致")
    return reasons


def paper_progress(
    *,
    logs_dir: Path | None = None,
    ledger_path: Path | None = None,
    min_calendar_days: int = DEFAULT_MIN_CALENDAR_DAYS,
    min_trading_days: int = DEFAULT_MIN_TRADING_DAYS,
    refresh: bool = False,
    venue: str = "schwab",
    strategy_mode: str = DEFAULT_STRATEGY_MODE,
    checked_at: datetime | None = None,
    verified_fills: int | None = None,
) -> dict:
    """只读检查模拟盘进度：绝不写入 paper_validation.json。"""
    expected = paper_scope(venue, strategy_mode)
    default_logs, default_ledger, _ = paper_paths(venue, strategy_mode)
    logs_root = Path(logs_dir or default_logs)
    ledger_file = Path(ledger_path or default_ledger)

    jsonl_paths: list[Path] = []
    max_jsonl_mtime_ns = -1
    if logs_root.is_dir():
        jsonl_paths = sorted(logs_root.glob("*.jsonl"))
        max_jsonl_mtime_ns = 0
        for p in jsonl_paths:
            try:
                st_ns = p.stat().st_mtime_ns
                if st_ns > max_jsonl_mtime_ns:
                    max_jsonl_mtime_ns = st_ns
            except OSError:
                max_jsonl_mtime_ns = -2
                break
    len_jsonl = len(jsonl_paths)

    try:
        ledger_mtime_ns = ledger_file.stat().st_mtime_ns if ledger_file.is_file() else -1
    except OSError:
        ledger_mtime_ns = -2

    cache_key = (
        str(logs_root),
        max_jsonl_mtime_ns,
        len_jsonl,
        str(ledger_file),
        ledger_mtime_ns,
        min_calendar_days,
        min_trading_days,
        venue, strategy_mode, checked_at,
    )
    if not refresh and max_jsonl_mtime_ns != -2 and ledger_mtime_ns != -2:
        with _PROGRESS_CACHE_LOCK:
            cached = _PROGRESS_CACHE.get(cache_key)
            if cached is not None:
                return _clone_progress(cached)

    reasons: list[str] = []
    paper_id = ""
    now = datetime.now(timezone.utc)
    fill_count = 0
    fill_digest = ""
    if not ledger_file.is_file():
        reasons.append("缺少模拟盘账本 ledger.json")
    else:
        try:
            ledger = json.loads(ledger_file.read_text(encoding="utf-8"))
            scope = ledger.get("paper_scope") or {}
            ident = scope.get("paper_id")
            if (not isinstance(ident, str) or not re.fullmatch("[0-9a-f]{32}", ident)
                    or scope != {**expected, "paper_id": ident}):
                reasons.append("模拟账本缺少来源或与当前策略、市场、渠道不符")
            else:
                paper_id = ident
            reasons.extend(_check_ledger(ledger, now))
            fill_count = len(ledger["fills"])
            # 允许追加新成交，拒绝验收时已有的成交被替换、删减或改动。
            prefix = ledger["fills"][:verified_fills]
            payload = json.dumps([ledger["initial_capital"], prefix], sort_keys=True, allow_nan=False)
            fill_digest = hashlib.sha256(payload.encode()).hexdigest()
            if checked_at and any(evidence_time(f["timestamp"]) > checked_at for f in prefix):
                reasons.append("验收时尚未发生的成交不能充当原始证据")
        except (OSError, ValueError, TypeError, AttributeError, KeyError, OverflowError):
            reasons.append("模拟盘账本或成交记录无法核实")

    calendar_days: set[date] = set()
    trading_days: set[date] = set()
    prior_calendar: set[date] = set()
    prior_trading: set[date] = set()
    crypto = expected["market"] == "crypto_spot"
    crashes = 0
    if not logs_root.is_dir():
        reasons.append("缺少模拟盘运行日志目录")
    else:
        for path in jsonl_paths:
            try:
                lines = path.read_text(encoding="utf-8").splitlines()
            except (OSError, UnicodeError):
                reasons.append(f"无法读取日志文件 {path.name}")
                continue
            for line in lines:
                if not line.strip():
                    continue
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    reasons.append(f"日志 {path.name} 存在损坏 JSON 行")
                    continue
                if not isinstance(row, dict) or not isinstance(row.get("data", {}), dict):
                    reasons.append(f"日志 {path.name} 存在无效事件")
                    continue
                ev = str(row.get("event") or "")
                data = row.get("data") or {}
                mode = data.get("mode")
                if mode != "paper" and ev in {"loop", "heartbeat", "order", "error"}:
                    continue
                if ev in {"crash", "fatal"}:
                    crashes += 1
                    continue
                if ev in {"loop", "heartbeat"}:
                    if (not paper_id or data.get("paper_id") != paper_id
                            or any(data.get(k) != v for k, v in expected.items())
                            or any(data.get(flag, False) is not False for flag in (
                                "dry_run_orders", "kill_switch", "safe_paused", "cycle_exit_error",
                            ))):
                        continue
                    raw_time = str(row.get("time") or "")
                    try:
                        stamp = evidence_time(raw_time)
                        if stamp > now:
                            raise ValueError
                        dt = stamp.astimezone(timezone.utc if crypto else ET)
                    except (ValueError, OverflowError):
                        reasons.append(f"日志 {path.name} 的时间无法核实或晚于验收时点")
                        continue
                    day = dt.date()
                    calendar_days.add(day)
                    if checked_at is not None and stamp <= checked_at:
                        prior_calendar.add(day)
                    if ev == "loop" and (crypto or is_regular_session(dt)):
                        trading_days.add(day)
                        if checked_at is not None and stamp <= checked_at:
                            prior_trading.add(day)

    if len(calendar_days) < min_calendar_days:
        reasons.append(f"有效运行日历天数不足：{len(calendar_days)} / {min_calendar_days}")
    if len(trading_days) < min_trading_days:
        reasons.append(f"有效交易日数不足：{len(trading_days)} / {min_trading_days}")
    if crashes > 0:
        reasons.append(f"检测到 {crashes} 次未处理崩溃事件")

    if calendar_days:
        first_day = min(calendar_days)
        last_day = max(calendar_days)
        cur = first_day
        missing_hb: list[str] = []
        while cur <= last_day:
            # 3 个月长周期核验聚焦美股交易日心跳连续性（周末休市关机/重启不误伤，盘中交易日缺席仍严格拦截）
            if (crypto or is_trading_day(cur)) and cur not in calendar_days:
                missing_hb.append(cur.isoformat())
            cur += timedelta(days=1)
        if missing_hb:
            reasons.append(f"以下交易日缺少运行心跳：{', '.join(missing_hb[:5])}")

    out = {
        **expected, "paper_id": paper_id,
        "fill_count": fill_count, "fill_digest": fill_digest,
        "prior_calendar_days": len(prior_calendar), "prior_trading_days": len(prior_trading),
        "ready": len(reasons) == 0,
        "calendar_days": len(calendar_days),
        "min_calendar_days": min_calendar_days,
        "trading_days": len(trading_days),
        "min_trading_days": min_trading_days,
        "crashes": crashes,
        "reasons": reasons,
    }
    if checked_at is None and max_jsonl_mtime_ns != -2 and ledger_mtime_ns != -2:
        with _PROGRESS_CACHE_LOCK:
            if len(_PROGRESS_CACHE) >= 64:
                _PROGRESS_CACHE.clear()
            _PROGRESS_CACHE[cache_key] = _clone_progress(out)
    return out


def validate_paper(
    *,
    logs_dir: Path | None = None,
    ledger_path: Path | None = None,
    output_path: Path | None = None,
    min_calendar_days: int = DEFAULT_MIN_CALENDAR_DAYS,
    min_trading_days: int = DEFAULT_MIN_TRADING_DAYS,
    venue: str = "schwab",
    strategy_mode: str = DEFAULT_STRATEGY_MODE,
) -> dict:
    """校验模拟盘是否已满足至少 3 个月（90 个日历日、60 个交易日）且账本/日志一致，并保存结论。"""
    out_file = Path(output_path or paper_paths(venue, strategy_mode)[2])
    prog = paper_progress(
        logs_dir=logs_dir, ledger_path=ledger_path,
        min_calendar_days=min_calendar_days, min_trading_days=min_trading_days, refresh=True,
        venue=venue, strategy_mode=strategy_mode,
    )
    result = {
        "pass": prog["ready"],
        **paper_scope(venue, strategy_mode), "paper_id": prog["paper_id"],
        "fill_count": prog["fill_count"], "fill_digest": prog["fill_digest"],
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "calendar_days": prog["calendar_days"],
        "trading_days": prog["trading_days"],
        "crashes": prog["crashes"],
        "reasons": prog["reasons"],
    }
    try:
        atomic_write_json(out_file, result)
    except OSError:
        result["pass"] = False
        result["reasons"].append("模拟盘验收报告写入失败")
    return result


def verified_paper_report(
    venue: str, strategy_mode: str, *, validation_path: Path | None = None,
    terminal_dir: Path | None = None,
) -> dict | None:
    """按报告当时的记录重新计数，同时检验当前账本和后续崩溃。"""
    if venue not in VENUE_PRESETS or (strategy_mode == MANUAL_STRATEGY and venue not in {"schwab", "binance"}):
        return None
    logs, ledger, default_report = paper_paths(venue, strategy_mode, terminal_dir)
    path = Path(validation_path or default_report)
    try:
        raw = path.read_bytes()
        report = json.loads(raw)
        checked = evidence_time(report["checked_at"])
        if (report.get("pass") is not True or report.get("reasons") != []
                or checked > datetime.now(timezone.utc) or type(report.get("crashes")) is not int
                or report["crashes"] != 0 or type(report.get("calendar_days")) is not int
                or report["calendar_days"] < DEFAULT_MIN_CALENDAR_DAYS
                or type(report.get("trading_days")) is not int
                or not DEFAULT_MIN_TRADING_DAYS <= report["trading_days"] <= report["calendar_days"]
                or type(report.get("fill_count")) is not int or report["fill_count"] < 0
                or any(report.get(k) != v for k, v in paper_scope(venue, strategy_mode).items())):
            return None
        fresh = paper_progress(logs_dir=logs, ledger_path=ledger, venue=venue, strategy_mode=strategy_mode,
                               refresh=True, checked_at=checked, verified_fills=report["fill_count"])
        if (fresh["ready"] and fresh["paper_id"] == report.get("paper_id")
                and fresh["fill_count"] >= report["fill_count"] and fresh["fill_digest"] == report.get("fill_digest")
                and fresh["prior_calendar_days"] == report["calendar_days"]
                and fresh["prior_trading_days"] == report["trading_days"] and path.read_bytes() == raw):
            return report
    except (OSError, ValueError, TypeError, KeyError, OverflowError):
        return None
    return None
