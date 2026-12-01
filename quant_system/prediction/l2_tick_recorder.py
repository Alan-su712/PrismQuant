"""Polymarket CLOB L2 + 币安同步现价点时快照录制器（零外部依赖，按日 gzip 压缩滚动）。

核心用途：
- 在 7×24 自治巡检每轮拿到真实 CLOB L2 盘口与币安现价时，顺手将紧凑点时快照追加落盘至
  `.runtime/quant_system/prediction/l2_snapshots/l2_ticks_YYYY-MM-DD.jsonl.gz`；
- 解决离线回测缺少真实历史 Polymarket L2 Bid/Ask 深度的问题，为后续 Post-Only Maker 零费率挂单
  策略提供 100% 真实、零未来函数的逐秒级订单簿回放数据集；
- 自动清理超过 retention_days（默认 14 天）的历史分片，避免长期挂机占满磁盘。
"""

from __future__ import annotations

import gzip
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from quant_system.io_utils import FileLock
from quant_system.paths import PREDICTION_L2_SNAPSHOTS_DIR

_SNAPSHOT_FIELDS: tuple[str, ...] = (
    "market_id",
    "underlying_symbol",
    "short_interval_sec",
    "event_start_utc",
    "end_date",
    "seconds_to_expiry",
    "spot_price",
    "window_open_price",
    "sigma_1m_pct",
    "z_price",
    "raw_model_prob_yes",
    "calibrated_prob_yes",
    "market_prob_yes",
    "clob_best_bid_yes",
    "clob_best_ask_yes",
    "clob_best_bid_no",
    "clob_best_ask_no",
    "clob_bid_depth_yes_usd",
    "clob_bid_depth_no_usd",
    "clob_depth_usd",
    "entry_slippage_bps",
)


def _prune_old_snapshots(target_dir: Path, ref_now: datetime, retention_days: int) -> int:
    keep_days = max(1, int(retention_days))
    cutoff_day = (ref_now - timedelta(days=keep_days)).strftime("%Y-%m-%d")
    removed = 0
    for fpath in target_dir.glob("l2_ticks_*.jsonl.gz"):
        stem = fpath.name
        if not stem.startswith("l2_ticks_") or len(stem) < len("l2_ticks_YYYY-MM-DD.jsonl.gz"):
            continue
        day_str = stem[len("l2_ticks_") : len("l2_ticks_") + 10]
        if day_str < cutoff_day:
            try:
                fpath.unlink(missing_ok=True)
                removed += 1
            except OSError:
                pass
    return removed


def record_prediction_l2_snapshot(
    rows: list[dict[str, Any]],
    *,
    now: datetime | None = None,
    snapshots_dir: Path | None = None,
    retention_days: int = 14,
) -> dict[str, Any]:
    """将当前轮次中带有真实 CLOB L2 盘口的超短加密市场快照追加写入按日滚动的 gzip JSONL。"""
    items: list[dict[str, Any]] = []
    for r in rows or []:
        if not isinstance(r, dict):
            continue
        if not r.get("is_crypto_short") or str(r.get("book_source") or "") != "CLOB_L2":
            continue
        snap_item = {k: r.get(k) for k in _SNAPSHOT_FIELDS if r.get(k) is not None}
        if snap_item.get("market_id"):
            items.append(snap_item)

    if not items:
        return {"ok": True, "recorded": 0, "file": "", "ts_utc": ""}

    ref_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    ts_iso = ref_now.isoformat(timespec="seconds")
    day_tag = ref_now.strftime("%Y-%m-%d")
    target_dir = Path(snapshots_dir or PREDICTION_L2_SNAPSHOTS_DIR)
    target_dir.mkdir(parents=True, exist_ok=True)
    day_file = target_dir / f"l2_ticks_{day_tag}.jsonl.gz"

    frame = {
        "ts_utc": ts_iso,
        "count": len(items),
        "markets": items,
    }
    payload_bytes = (json.dumps(frame, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")

    with FileLock(target_dir / ".l2_recorder.lock"):
        with gzip.open(day_file, "ab", compresslevel=5) as gz:
            gz.write(payload_bytes)
        _prune_old_snapshots(target_dir, ref_now, retention_days)

    return {
        "ok": True,
        "recorded": len(items),
        "file": day_file.name,
        "ts_utc": ts_iso,
    }


def load_prediction_l2_snapshots(
    snapshots_dir: Path | None = None,
    *,
    max_frames: int = 5000,
) -> list[dict[str, Any]]:
    """按时间顺序读取本地录制的 CLOB L2 快照帧（自动跳过损坏尾行，供零未来回放使用）。"""
    target_dir = Path(snapshots_dir or PREDICTION_L2_SNAPSHOTS_DIR)
    if not target_dir.is_dir():
        return []
    limit = max(1, int(max_frames))
    frames: list[dict[str, Any]] = []
    for fpath in sorted(target_dir.glob("l2_ticks_*.jsonl.gz")):
        try:
            with gzip.open(fpath, "rt", encoding="utf-8", errors="ignore") as gz:
                for line in gz:
                    raw = line.strip()
                    if not raw:
                        continue
                    try:
                        obj = json.loads(raw)
                        if isinstance(obj, dict) and isinstance(obj.get("markets"), list):
                            frames.append(obj)
                    except json.JSONDecodeError:
                        continue
        except OSError:
            continue
    if len(frames) > limit:
        frames = frames[-limit:]
    return frames


def summarize_l2_recorder_status(snapshots_dir: Path | None = None) -> dict[str, Any]:
    """轻量汇总本地 L2 快照录制目录元数据（不解压正文，O(文件数) 零开销）。"""
    target_dir = Path(snapshots_dir or PREDICTION_L2_SNAPSHOTS_DIR)
    if not target_dir.is_dir():
        return {"files_count": 0, "latest_file": "", "total_bytes": 0}
    files = sorted(target_dir.glob("l2_ticks_*.jsonl.gz"))
    total_bytes = 0
    for fp in files:
        try:
            total_bytes += fp.stat().st_size
        except OSError:
            pass
    return {
        "files_count": len(files),
        "latest_file": files[-1].name if files else "",
        "total_bytes": total_bytes,
    }
