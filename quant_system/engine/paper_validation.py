"""3 个月（90 日历天 / 60 交易日）模拟盘运行验收：日历日数、交易日数、零崩溃、账本成交复算、交易日心跳。"""

from __future__ import annotations

import json
import threading
from datetime import date, datetime, timedelta
from pathlib import Path

from quant_system.calendar import ET, is_trading_day
from quant_system.io_utils import atomic_write_json
from quant_system.paths import LOGS_DIR, PAPER_LEDGER_PATH, PAPER_VALIDATION_PATH

DEFAULT_MIN_CALENDAR_DAYS: int = 90
DEFAULT_MIN_TRADING_DAYS: int = 60

_PROGRESS_CACHE_LOCK = threading.Lock()
_PROGRESS_CACHE: dict[tuple, dict] = {}


def _clone_progress(entry: dict) -> dict:
    copied = dict(entry)
    copied["reasons"] = list(entry.get("reasons") or [])
    return copied


def paper_progress(
    *,
    logs_dir: Path | None = None,
    ledger_path: Path | None = None,
    min_calendar_days: int = DEFAULT_MIN_CALENDAR_DAYS,
    min_trading_days: int = DEFAULT_MIN_TRADING_DAYS,
) -> dict:
    """只读检查模拟盘进度：绝不写入 paper_validation.json。"""
    logs_root = Path(logs_dir or LOGS_DIR)
    ledger_file = Path(ledger_path or PAPER_LEDGER_PATH)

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
    )
    if max_jsonl_mtime_ns != -2 and ledger_mtime_ns != -2:
        with _PROGRESS_CACHE_LOCK:
            cached = _PROGRESS_CACHE.get(cache_key)
            if cached is not None:
                return _clone_progress(cached)

    reasons: list[str] = []

    calendar_days: set[date] = set()
    trading_days: set[date] = set()
    heartbeat_days: set[date] = set()
    crashes = 0

    if not logs_root.is_dir():
        reasons.append("缺少模拟盘运行日志目录")
    else:
        for path in jsonl_paths:
            try:
                lines = path.read_text(encoding="utf-8").splitlines()
            except OSError:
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
                ev = str(row.get("event") or "")
                data = row.get("data") or {}
                mode = data.get("mode", "paper")
                if mode != "paper" and ev in {"loop", "heartbeat", "order", "error"}:
                    continue
                if ev in {"crash", "fatal"}:
                    crashes += 1
                    continue
                if ev in {"loop", "heartbeat"}:
                    raw_time = str(row.get("time") or "")
                    try:
                        dt = datetime.fromisoformat(raw_time.replace("Z", "+00:00")).astimezone(ET)
                    except ValueError:
                        continue
                    day = dt.date()
                    calendar_days.add(day)
                    heartbeat_days.add(day)
                    # 交易日只认盘中的 loop（证明真的在开盘时间跑过策略），盘外心跳不算
                    if ev == "loop" and is_trading_day(day):
                        trading_days.add(day)

    if len(calendar_days) < min_calendar_days:
        reasons.append(f"有效运行日历天数不足：{len(calendar_days)} / {min_calendar_days}")
    if len(trading_days) < min_trading_days:
        reasons.append(f"有效美股交易日数不足：{len(trading_days)} / {min_trading_days}")
    if crashes > 0:
        reasons.append(f"检测到 {crashes} 次未处理崩溃事件")

    if calendar_days:
        first_day = min(calendar_days)
        last_day = max(calendar_days)
        cur = first_day
        missing_hb: list[str] = []
        while cur <= last_day:
            # 3 个月长周期核验聚焦美股交易日心跳连续性（周末休市关机/重启不误伤，盘中交易日缺席仍严格拦截）
            if is_trading_day(cur) and cur not in heartbeat_days:
                missing_hb.append(cur.isoformat())
            cur += timedelta(days=1)
        if missing_hb:
            reasons.append(f"以下美股交易日缺少运行心跳：{', '.join(missing_hb[:5])}")

    # 复算模拟盘账本现金与持仓是否与 fills 一致
    if not ledger_file.is_file():
        reasons.append("缺少模拟盘账本 ledger.json")
    else:
        try:
            ledger = json.loads(ledger_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            reasons.append("模拟盘账本 JSON 损坏")
            ledger = None
        if isinstance(ledger, dict):
            recalc_cash = float(ledger.get("initial_capital", 100.0))
            recalc_pos: dict[str, float] = {}
            for fill in ledger.get("fills") or []:
                sym = str(fill.get("symbol") or "").upper()
                side = str(fill.get("side") or "").upper()
                qty = float(fill.get("quantity") or 0.0)
                price = float(fill.get("price") or 0.0)
                notional = float(fill.get("notional", qty * price))
                if side == "BUY":
                    recalc_cash -= notional
                    recalc_pos[sym] = round(recalc_pos.get(sym, 0.0) + qty, 4)
                elif side == "SELL":
                    recalc_cash += notional
                    recalc_pos[sym] = round(recalc_pos.get(sym, 0.0) - qty, 4)
                    if recalc_pos[sym] <= 1e-6:
                        recalc_pos.pop(sym, None)
            margin_interest = float(ledger.get("margin_interest_paid", 0.0) or 0.0)
            fees_paid = float(ledger.get("fees_paid", 0.0) or 0.0)
            recalc_cash -= margin_interest + fees_paid
            actual_cash = float(ledger.get("cash", -1.0))
            if abs(recalc_cash - actual_cash) > 0.05:
                reasons.append(f"模拟账本现金复算不一致：期望 {recalc_cash:.2f} vs 实际 {actual_cash:.2f}")
            actual_pos = {
                str(sym).upper(): round(float(info.get("quantity", 0.0)), 4)
                for sym, info in (ledger.get("positions") or {}).items()
                if float(info.get("quantity", 0.0)) > 1e-6
            }
            if set(recalc_pos.keys()) != set(actual_pos.keys()):
                reasons.append("模拟账本持仓标的与成交复算不一致")
            else:
                for sym, qty in recalc_pos.items():
                    if abs(qty - actual_pos[sym]) > 1e-3:
                        reasons.append(f"{sym} 持仓数量复算不一致：{qty} vs {actual_pos[sym]}")

    out = {
        "ready": len(reasons) == 0,
        "calendar_days": len(calendar_days),
        "min_calendar_days": min_calendar_days,
        "trading_days": len(trading_days),
        "min_trading_days": min_trading_days,
        "crashes": crashes,
        "reasons": reasons,
    }
    if max_jsonl_mtime_ns != -2 and ledger_mtime_ns != -2:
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
) -> dict:
    """校验模拟盘是否已满足至少 3 个月（90 个日历日、60 个交易日）且账本/日志一致，并保存结论。"""
    out_file = Path(output_path or PAPER_VALIDATION_PATH)
    prog = paper_progress(
        logs_dir=logs_dir, ledger_path=ledger_path,
        min_calendar_days=min_calendar_days, min_trading_days=min_trading_days,
    )
    result = {
        "pass": prog["ready"],
        "checked_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "calendar_days": prog["calendar_days"],
        "trading_days": prog["trading_days"],
        "crashes": prog["crashes"],
        "reasons": prog["reasons"],
    }
    try:
        atomic_write_json(out_file, result)
    except OSError:
        pass
    return result
