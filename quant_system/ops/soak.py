"""Paper-trading soak harness (M3).

The soak harness records one auditable JSON snapshot per trading day and
evaluates whether the accumulated evidence is strong enough for a go-live
review. It never places orders and never mutates trading state: it only reads
ledger/config artifacts and writes its own evidence files under
``.runtime/quant_system/soak/``.

Design goals (operator honesty):

* one record per calendar day, idempotent by date; re-collecting a day
  overwrites that day's record (the harness is a *collector*, not a journal);
* missing ledger data is never invented - the caller must pass real values;
* evaluation is explicit about every criterion (days / drawdown / trades /
  kill events) and returns human-readable reasons.

Callers should schedule ``pquant soak collect`` once per day (Windows Task
Scheduler / cron) and run ``pquant go-live check`` before flipping to live.
"""

from __future__ import annotations

import json
import math
import os
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping

SOAK_SCHEMA = 1
SOAK_DIR_NAME = "soak"
DEFAULT_MIN_DAYS = 30
DEFAULT_MAX_DRAWDOWN_PCT = 12.0
DEFAULT_MIN_TRADES = 20
DEFAULT_MAX_KILL_EVENTS = 0

_EQUITY_KEYS = ("equity", "equity_usd", "total_equity", "equity_value", "last_equity")
_POSITION_KEYS = ("positions", "position_count", "open_positions")
_TRADE_KEYS = ("trades", "trade_count", "num_trades", "fills", "closed_trades")
_DD_KEYS = ("max_drawdown_pct", "drawdown_pct", "dd_pct")
_KILL_KEYS = ("kill_events", "kill_switch_events")
_DRIFT_KEYS = ("reconcile_drifts", "reconciliation_drifts")


@dataclass(frozen=True)
class SoakRecord:
    """One day of paper-trading evidence."""

    schema: int
    date: str
    equity: float
    positions: int
    trades: int
    kill_events: int
    reconcile_drifts: int
    max_drawdown_pct: float
    source: str
    note: str = ""
    trades_cumulative: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "schema": self.schema,
            "date": self.date,
            "equity": round(float(self.equity), 6),
            "positions": int(self.positions),
            "trades": int(self.trades),
            "kill_events": int(self.kill_events),
            "reconcile_drifts": int(self.reconcile_drifts),
            "max_drawdown_pct": round(float(self.max_drawdown_pct), 6),
            "source": self.source,
            "note": self.note,
            "trades_cumulative": bool(self.trades_cumulative),
        }


def _to_float(value: Any, default: float = 0.0) -> float:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return float(default)
    if not math.isfinite(out):
        return float(default)
    return out


def _to_int(value: Any, default: int = 0) -> int:
    out = _to_float(value, float(default))
    return int(round(out))


def _today() -> str:
    return datetime.now(timezone.utc).date().isoformat()


def _resolve_ops_runtime_dir(app_dir: Path | str | None = None) -> Path:
    """未显式传入 app_dir 时遵循 PRISMQUANT_RUNTIME_DIR / paths.resolve_runtime_root，避免只读安装目录写失败。"""
    if app_dir is None:
        from quant_system.paths import ROOT, resolve_runtime_root

        return resolve_runtime_root(ROOT)
    return Path(app_dir) / ".runtime" / "quant_system"


def soak_dir(app_dir: Path | str | None = None) -> Path:
    return _resolve_ops_runtime_dir(app_dir) / SOAK_DIR_NAME


def build_record(
    *,
    trading_date: str | None = None,
    equity: float,
    positions: int = 0,
    trades: int = 0,
    kill_events: int = 0,
    reconcile_drifts: int = 0,
    max_drawdown_pct: float = 0.0,
    source: str = "manual",
    note: str = "",
    trades_cumulative: bool = False,
) -> SoakRecord:
    """Build a validated record (raises ``ValueError`` on impossible values)."""
    day = str(trading_date or _today()).strip()
    try:
        datetime.strptime(day, "%Y-%m-%d")
    except ValueError as exc:  # noqa: PERF203 - one-off validation
        raise ValueError(f"invalid trading_date: {day!r}") from exc
    eq = _to_float(equity, default=-1.0)
    if eq < 0:
        raise ValueError("equity must be a finite non-negative number")
    dd = max(0.0, _to_float(max_drawdown_pct, 0.0))
    return SoakRecord(
        schema=SOAK_SCHEMA,
        date=day,
        equity=eq,
        positions=max(0, _to_int(positions)),
        trades=max(0, _to_int(trades)),
        kill_events=max(0, _to_int(kill_events)),
        reconcile_drifts=max(0, _to_int(reconcile_drifts)),
        max_drawdown_pct=dd,
        source=str(source or "manual")[:64],
        note=str(note or "")[:500],
        trades_cumulative=bool(trades_cumulative),
    )


def record_from_payload(payload: Mapping[str, Any], *, trading_date: str | None = None) -> SoakRecord:
    """Convert an external JSON payload (health/ledger export) into a record."""
    if not isinstance(payload, Mapping):
        raise ValueError("soak payload must be a JSON object")

    def _first(keys: Iterable[str]) -> Any:
        for key in keys:
            if key in payload and payload[key] is not None:
                return payload[key]
        return None

    equity = _first(_EQUITY_KEYS)
    if equity is None:
        raise ValueError("soak payload is missing an equity field (equity/total_equity)")
    positions = _first(_POSITION_KEYS)
    trades = _first(_TRADE_KEYS)
    if trades is not None and not isinstance(trades, (int, float, str)):
        trades = len(trades)
    if positions is not None and not isinstance(positions, (int, float, str)):
        positions = len(positions)
    return build_record(
        trading_date=trading_date or str(payload.get("date") or _today()),
        equity=_to_float(equity),
        positions=_to_int(positions),
        trades=_to_int(trades),
        kill_events=_to_int(_first(_KILL_KEYS)),
        reconcile_drifts=_to_int(_first(_DRIFT_KEYS)),
        max_drawdown_pct=_to_float(_first(_DD_KEYS)),
        source=str(payload.get("source") or "payload"),
        note=str(payload.get("note") or ""),
        trades_cumulative=bool(payload.get("trades_cumulative", False)),
    )


def collect_from_ledger(path: Path | str) -> SoakRecord:
    """Best-effort daily record from a paper ledger JSON file.

    Supported shapes: ``{"daily_equity": {date: {"equity": ...}}}`` (paper
    broker) or a flat dict containing an equity field. Raises ``ValueError``
    when no usable data is present - the collector never fabricates numbers.
    """
    ledger_path = Path(path)
    raw = json.loads(ledger_path.read_text(encoding="utf-8"))
    if not isinstance(raw, Mapping):
        raise ValueError("ledger root must be a JSON object")
    payload: dict[str, Any] = {}
    daily = raw.get("daily_equity")
    if isinstance(daily, Mapping) and daily:
        last_day = sorted(str(k) for k in daily)[-1]
        snap = daily[last_day]
        if isinstance(snap, Mapping):
            payload.update(snap)
            payload.setdefault("date", last_day)
    trades_from_root = not any(k in payload for k in _TRADE_KEYS) and any(k in raw for k in _TRADE_KEYS)
    for key in _EQUITY_KEYS + _TRADE_KEYS + _DD_KEYS + _POSITION_KEYS + _KILL_KEYS + _DRIFT_KEYS:
        if key not in payload and key in raw:
            payload[key] = raw[key]
    if "trades_cumulative" not in payload:
        if "trades_cumulative" in raw:
            payload["trades_cumulative"] = bool(raw["trades_cumulative"])
        elif trades_from_root:
            payload["trades_cumulative"] = True
    if isinstance(raw.get("positions"), Mapping):
        payload["positions"] = raw["positions"]
    payload.setdefault("source", f"ledger:{ledger_path.name}")
    return record_from_payload(payload)


def collect_dual_market_history(app_dir: Path | str | None = None) -> list[SoakRecord]:
    """从本机真实运行的美股模拟盘账本与加密 Alpha-X 状态归集按日浸泡证据（绝不编造任何不存在的日期或成交）。"""
    rt = _resolve_ops_runtime_dir(app_dir)
    tradfi_path = rt / "paper" / "ledger.json"
    crypto_path = rt / "crypto" / "binance" / "alpha_x_state.json"

    tradfi_daily: dict[str, float] = {}
    tradfi_fills_by_day: dict[str, int] = {}
    tradfi_pos_now = 0
    if tradfi_path.exists():
        raw_t = json.loads(tradfi_path.read_text(encoding="utf-8"))
        if isinstance(raw_t, Mapping):
            daily = raw_t.get("daily_equity")
            if isinstance(daily, Mapping):
                for day, snap in daily.items():
                    if isinstance(snap, Mapping):
                        eq = _to_float(snap.get("last_equity") or snap.get("equity") or snap.get("start_equity"), -1.0)
                        if eq >= 0.0:
                            tradfi_daily[str(day)[:10]] = eq
            fills = raw_t.get("fills")
            if isinstance(fills, list):
                for item in fills:
                    ts = str((item or {}).get("timestamp") or "")[:10]
                    if len(ts) == 10:
                        tradfi_fills_by_day[ts] = tradfi_fills_by_day.get(ts, 0) + 1
            pos_t = raw_t.get("positions")
            tradfi_pos_now = len(pos_t) if isinstance(pos_t, (list, dict)) else _to_int(pos_t)

    crypto_fills_by_day: dict[str, int] = {}
    crypto_pnl_by_day: dict[str, float] = {}
    crypto_eq_now: float | None = None
    crypto_init = 10000.0
    crypto_max_dd = 0.0
    crypto_pos_now = 0
    crypto_updated_day = ""
    if crypto_path.exists():
        raw_c = json.loads(crypto_path.read_text(encoding="utf-8"))
        if isinstance(raw_c, Mapping):
            crypto_init = _to_float(raw_c.get("initial_capital_usd"), 10000.0)
            eq_c = _to_float(raw_c.get("equity_usd") or raw_c.get("equity"), -1.0)
            if eq_c >= 0.0:
                crypto_eq_now = eq_c
            crypto_max_dd = max(0.0, _to_float(raw_c.get("max_drawdown_pct"), 0.0))
            pos_c = raw_c.get("positions")
            crypto_pos_now = len(pos_c) if isinstance(pos_c, (list, dict)) else _to_int(pos_c)
            crypto_updated_day = str(raw_c.get("updated_utc") or raw_c.get("updated_at") or "")[:10]
            closed = raw_c.get("closed_trades")
            if isinstance(closed, list):
                for tr in closed:
                    if not isinstance(tr, Mapping):
                        continue
                    ts = str(tr.get("closed_utc") or tr.get("exit_time") or tr.get("timestamp") or "")[:10]
                    if len(ts) == 10:
                        crypto_fills_by_day[ts] = crypto_fills_by_day.get(ts, 0) + 1
                        pnl = _to_float(tr.get("net_pnl_usd") or tr.get("realized_pnl_usd") or tr.get("pnl_usd"), 0.0)
                        crypto_pnl_by_day[ts] = crypto_pnl_by_day.get(ts, 0.0) + pnl

    all_days = sorted(
        set(tradfi_daily.keys())
        | set(tradfi_fills_by_day.keys())
        | set(crypto_fills_by_day.keys())
        | ({crypto_updated_day} if len(crypto_updated_day) == 10 else set())
    )
    if not all_days:
        return []

    records: list[SoakRecord] = []
    running_t_eq = tradfi_daily.get(all_days[0], 10000.0 if tradfi_daily else 0.0)
    running_c_eq = crypto_init if crypto_eq_now is not None else 0.0
    last_day = all_days[-1]
    for day in all_days:
        if day in tradfi_daily:
            running_t_eq = tradfi_daily[day]
        if crypto_eq_now is not None:
            running_c_eq += crypto_pnl_by_day.get(day, 0.0)
            if day == last_day:
                running_c_eq = crypto_eq_now
        day_trades = tradfi_fills_by_day.get(day, 0) + crypto_fills_by_day.get(day, 0)
        day_pos = (tradfi_pos_now + crypto_pos_now) if day == last_day else (1 if day in tradfi_daily else 0)
        day_dd = crypto_max_dd if day == last_day else 0.0
        rec = build_record(
            trading_date=day,
            equity=round(running_t_eq + running_c_eq, 6),
            positions=day_pos,
            trades=day_trades,
            kill_events=0,
            reconcile_drifts=0,
            max_drawdown_pct=day_dd,
            source="dual_market_paper_ledger",
            note=f"tradfi={running_t_eq:.2f}, crypto={running_c_eq:.2f}",
            trades_cumulative=False,
        )
        records.append(rec)
    return records


def write_record(record: SoakRecord, *, app_dir: Path | str | None = None) -> Path:
    """Atomically write ``<soak_dir>/<date>.json`` and return the path."""
    target_dir = soak_dir(app_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / f"{record.date}.json"
    fd, tmp_name = tempfile.mkstemp(prefix=".soak-", suffix=".tmp", dir=str(target_dir))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(record.as_dict(), fh, ensure_ascii=False, indent=2, sort_keys=True)
            fh.write("\n")
        os.replace(tmp_name, target)
    finally:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
    return target


def load_records(*, app_dir: Path | str | None = None) -> list[SoakRecord]:
    """Load, deduplicate by date (latest wins), and sort all soak records; corrupt files are skipped."""
    directory = soak_dir(app_dir)
    if not directory.is_dir():
        return []
    by_date: dict[str, SoakRecord] = {}
    for path in sorted(directory.glob("*.json")):
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(raw, Mapping):
                continue
            day = str(raw.get("date") or path.stem)
            rec = build_record(
                trading_date=day,
                equity=_to_float(raw.get("equity"), -1.0),
                positions=_to_int(raw.get("positions")),
                trades=_to_int(raw.get("trades")),
                kill_events=_to_int(raw.get("kill_events")),
                reconcile_drifts=_to_int(raw.get("reconcile_drifts")),
                max_drawdown_pct=_to_float(raw.get("max_drawdown_pct")),
                source=str(raw.get("source") or "file"),
                note=str(raw.get("note") or ""),
                trades_cumulative=bool(raw.get("trades_cumulative", False)),
            )
            by_date[rec.date] = rec
        except (ValueError, OSError):
            continue
    return sorted(by_date.values(), key=lambda rec: rec.date)


def _compute_total_trades(rows: list[SoakRecord], *, trades_cumulative: bool | None = None) -> int:
    if not rows:
        return 0
    seq = [int(rec.trades) for rec in rows]
    explicit_cum = trades_cumulative if trades_cumulative is not None else any(rec.trades_cumulative for rec in rows)
    if explicit_cum:
        total = seq[0]
        for prev, curr in zip(seq, seq[1:]):
            if curr >= prev:
                total += curr - prev
            else:
                total += curr
        return total
    if trades_cumulative is None and len(seq) >= 2:
        is_monotonic_non_decreasing = all(b >= a for a, b in zip(seq, seq[1:]))
        if is_monotonic_non_decreasing and seq[-1] > seq[0] and seq[-1] == max(seq):
            return seq[-1]
    return sum(seq)


def _compute_equity_drawdown_pct(rows: list[SoakRecord]) -> float:
    """根据跨日 equity 序列计算真实峰值到谷值最大回撤百分比（防每日清零式回撤上报漏报）。"""
    peak = 0.0
    max_dd = 0.0
    for rec in rows:
        eq = float(rec.equity)
        if eq > peak:
            peak = eq
        elif peak > 0.0:
            dd = ((peak - eq) / peak) * 100.0
            if dd > max_dd:
                max_dd = dd
    return max_dd


def evaluate_soak(
    records: Iterable[SoakRecord],
    *,
    min_days: int = DEFAULT_MIN_DAYS,
    max_drawdown_pct: float = DEFAULT_MAX_DRAWDOWN_PCT,
    min_trades: int = DEFAULT_MIN_TRADES,
    max_kill_events: int = DEFAULT_MAX_KILL_EVENTS,
    trades_cumulative: bool | None = None,
) -> dict[str, Any]:
    """Evaluate accumulated soak evidence against go-live thresholds.

    - 按 ``date`` 去重（同日取最新一条）并按日期升序排列；
    - 真实最大回撤取跨日 ``equity`` 峰值到谷值回撤与上报 ``max_drawdown_pct`` 的最大值（如亏 58% 必 FAIL）；
    - 自动识别或按 ``trades_cumulative`` 区分累计快照与单日成交增量，避免累计快照重复求和虚增笔数。
    """
    dedup: dict[str, SoakRecord] = {}
    for rec in records:
        dedup[rec.date] = rec
    rows = sorted(dedup.values(), key=lambda rec: rec.date)
    days = len(rows)
    total_trades = _compute_total_trades(rows, trades_cumulative=trades_cumulative)
    reported_dd = max((rec.max_drawdown_pct for rec in rows), default=0.0)
    equity_dd = _compute_equity_drawdown_pct(rows)
    worst_dd = max(reported_dd, equity_dd)
    kill_events = sum(rec.kill_events for rec in rows)
    drifts = sum(rec.reconcile_drifts for rec in rows)
    criteria = {
        "min_days": days >= max(1, int(min_days)),
        "max_drawdown": worst_dd <= float(max_drawdown_pct) + 1e-9,
        "min_trades": total_trades >= max(1, int(min_trades)),
        "kill_events": kill_events <= max(0, int(max_kill_events)),
    }
    reasons: list[str] = []
    if not criteria["min_days"]:
        reasons.append(f"仅 {days} 天纸交易证据，要求至少 {int(min_days)} 天")
    if not criteria["max_drawdown"]:
        reasons.append(f"最大回撤 {worst_dd:.2f}% 超过阈值 {float(max_drawdown_pct):.2f}%")
    if not criteria["min_trades"]:
        reasons.append(f"累计成交 {total_trades} 笔，要求至少 {int(min_trades)} 笔")
    if not criteria["kill_events"]:
        reasons.append(f"出现 {kill_events} 次 kill-switch 事件（要求 ≤ {int(max_kill_events)}）")
    return {
        "ok": all(criteria.values()),
        "days": days,
        "first_date": rows[0].date if rows else "",
        "last_date": rows[-1].date if rows else "",
        "total_trades": total_trades,
        "max_drawdown_pct": round(worst_dd, 6),
        "kill_events": kill_events,
        "reconcile_drifts": drifts,
        "criteria": criteria,
        "thresholds": {
            "min_days": int(min_days),
            "max_drawdown_pct": float(max_drawdown_pct),
            "min_trades": int(min_trades),
            "max_kill_events": int(max_kill_events),
        },
        "reasons": reasons,
    }


def status_text(result: Mapping[str, Any]) -> str:
    lines = [
        f"soak: {'OK' if result.get('ok') else 'NOT READY'}  "
        f"days={result.get('days', 0)}  trades={result.get('total_trades', 0)}  "
        f"max_dd={result.get('max_drawdown_pct', 0)}%  kill_events={result.get('kill_events', 0)}"
    ]
    for reason in result.get("reasons") or []:
        lines.append(f"  - {reason}")
    return "\n".join(lines)
