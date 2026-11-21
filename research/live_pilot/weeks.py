"""连续对账周。connectivity_check 不计入。漏过的整周记失败并让连续计数归零。"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path


def _day(value: str) -> date:
    text = str(value)
    if "T" in text:
        text = text.split("T", 1)[0]
    return date.fromisoformat(text[:10])


def week_index(moment: str, fill_date: str) -> int:
    return (_day(moment) - _day(fill_date)).days // 7


_IGNORED_KINDS = {"connectivity_check", "reauth_detected", "token_baseline"}


def _rows(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            rows.append(json.loads(line))
    return rows


def _counts_toward_week(row: dict) -> bool:
    return row.get("kind") not in _IGNORED_KINDS and bool(row.get("time"))


def status_from_log(log_path: Path, fill_date: str, today: str) -> dict:
    elapsed = week_index(today, fill_date)
    rows = _rows(log_path)
    failed = []
    passed = []
    for index in range(max(elapsed, 0)):
        matched = [
            row for row in rows
            if _counts_toward_week(row) and week_index(str(row["time"]), fill_date) == index
        ]
        if not matched or any(row.get("consistent_with_expected") is not True for row in matched):
            failed.append(index)
        else:
            passed.append(index)
    streak = 0
    for index in range(elapsed - 1, -1, -1):
        if index in failed:
            break
        if index in passed:
            streak += 1
    current = [
        row for row in rows
        if _counts_toward_week(row)
        and week_index(str(row["time"]), fill_date) == elapsed
        and row.get("consistent_with_expected") is not True
    ]
    return {
        "elapsed_weeks": elapsed,
        "consecutive_consistent_weeks": streak,
        "has_failed_week": bool(failed) or bool(current),
        "failed_weeks": failed,
    }


def v2c_sources(reconcile_log: Path, reauth_log: Path | None = None) -> dict:
    """失败后的第一条成功，以及检测到重授权后的第一条成功。两条分开计。"""
    failure_then_success = []
    reauth_then_success = []
    if reauth_log is not None:
        for row in _rows(Path(reauth_log)):
            if row.get("record") == "success":
                failure_then_success.append(str(row.get("time") or ""))
    pending_reauth = False
    for row in _rows(Path(reconcile_log)):
        if row.get("kind") == "reauth_detected":
            if row.get("outcome") == "success":
                reauth_then_success.append(str(row.get("time") or ""))
                pending_reauth = False
            elif row.get("outcome") == "failure":
                pending_reauth = True
            continue
        if not pending_reauth or row.get("kind") in _IGNORED_KINDS:
            continue
        if row.get("time") and "consistent_with_expected" in row:
            reauth_then_success.append(str(row.get("time") or ""))
            pending_reauth = False
    return {
        "failure_then_success": failure_then_success,
        "reauth_then_success": reauth_then_success,
    }
