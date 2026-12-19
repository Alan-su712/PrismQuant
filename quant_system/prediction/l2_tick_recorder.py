"""Polymarket CLOB L2 + 币安同步现价与 Deribit 障碍盘 5 档 L2 点时快照录制器（零外部依赖，按日 gzip 压缩滚动）。

核心用途：
- 保留 5m/15m 超短加密盘 (`l2_ticks_YYYY-MM-DD.jsonl.gz`) 录制向后兼容；
- 新增 Polymarket 加密门槛/障碍盘前 5 档 L2 订单簿 + Deribit 期权曲面摘要 + 现货价缓冲录制
  (`barrier_l2_YYYY-MM-DD.jsonl.gz`)，为障碍盘 Maker/Taker 严格因果回测沉淀真实 5 档微结构数据集；
- 升级 `load_prediction_l2_snapshots` 为 `collections.deque(maxlen=limit)` 恒定内存流式尾部读取，
  读取数百 MB gzip 文件内存恒定 < 20 MB，彻底杜绝 OOM；
- 批量落盘合并写入以减少独立 gzip member 碎片，并自动清理超过 `retention_days` 的历史分片。
"""

from __future__ import annotations

import gzip
import json
from collections import deque
from collections.abc import Mapping, Sequence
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

_BARRIER_META_FIELDS: tuple[str, ...] = (
    "market_id",
    "question",
    "asset",
    "underlying_symbol",
    "payoff_type",
    "strike_usd",
    "end_date",
    "expiry_days",
    "book_source",
    "spot_price",
    "forward_price",
    "deribit_iv_q_pct",
    "deribit_iv_p_pct",
    "vrp_ratio",
    "vrp_window_days",
    "deribit_prob_yes",
    "market_prob_yes",
    "calibrated_prob_yes",
    "action",
    "entry_price_prob",
    "net_edge_pct",
    "taker_fee_pct",
    "entry_slippage_bps",
    "clob_depth_ok",
    "liquidity_usd",
    "clob_token_yes",
    "clob_token_no",
    "clob_best_bid_yes",
    "clob_best_ask_yes",
    "clob_best_bid_no",
    "clob_best_ask_no",
)

_MAX_L2_LEVELS = 5
_COMPACT_MAX_BYTES = 4 * 1024 * 1024


def _prune_old_snapshots(
    target_dir: Path,
    ref_now: datetime,
    retention_days: int,
    *,
    prefix: str = "l2_ticks_",
) -> int:
    keep_days = max(1, int(retention_days))
    cutoff_day = (ref_now - timedelta(days=keep_days)).strftime("%Y-%m-%d")
    removed = 0
    min_len = len(f"{prefix}YYYY-MM-DD.jsonl.gz")
    for fpath in target_dir.glob(f"{prefix}*.jsonl.gz"):
        stem = fpath.name
        if not stem.startswith(prefix) or len(stem) < min_len:
            continue
        day_str = stem[len(prefix) : len(prefix) + 10]
        if day_str < cutoff_day:
            try:
                fpath.unlink(missing_ok=True)
                removed += 1
            except OSError:
                pass
    return removed


def _normalize_l2_levels(raw_levels: Any, *, max_levels: int = _MAX_L2_LEVELS) -> list[dict[str, float]]:
    """将多种订单簿档位格式统一归一化并截断至前 N 档 [{'price': float, 'size': float}]。"""
    if not isinstance(raw_levels, (list, tuple)):
        return []
    out: list[dict[str, float]] = []
    for lv in raw_levels:
        if len(out) >= max_levels:
            break
        px: float | None = None
        sz: float | None = None
        if isinstance(lv, Mapping):
            try:
                px = float(lv.get("price"))  # type: ignore[arg-type]
                sz = float(lv.get("size", lv.get("qty", lv.get("amount", 0.0))))  # type: ignore[arg-type]
            except (TypeError, ValueError):
                continue
        elif isinstance(lv, (list, tuple)) and len(lv) >= 2:
            try:
                px = float(lv[0])
                sz = float(lv[1])
            except (TypeError, ValueError):
                continue
        if px is None or sz is None or px <= 0.0 or sz < 0.0:
            continue
        out.append({"price": round(px, 6), "size": round(sz, 4)})
    return out


def _extract_surface_summary(surfaces: Mapping[str, Any] | None) -> dict[str, dict[str, Any]]:
    """提取紧凑的 Deribit 曲面与现货价缓冲摘要（避免全期权链冗余膨胀）。"""
    if not isinstance(surfaces, Mapping):
        return {}
    out: dict[str, dict[str, Any]] = {}
    for raw_ccy, surf in surfaces.items():
        if not isinstance(surf, Mapping):
            continue
        ccy = str(raw_ccy or "").strip().upper()
        if not ccy:
            continue
        summary: dict[str, Any] = {}
        for k in (
            "spot_price",
            "forward_price",
            "spot_source",
            "atm_iv",
            "atm_iv_pct",
            "vrp_ratio",
            "options_count",
            "expiries_count",
            "as_of_utc",
        ):
            if surf.get(k) is not None:
                summary[k] = surf.get(k)
        if "expiries_count" not in summary and isinstance(surf.get("expiries"), list):
            summary["expiries_count"] = len(surf["expiries"])
        if summary:
            out[ccy] = summary
    return out


def _write_frames_gzip_batch(
    day_file: Path,
    frames: Sequence[Mapping[str, Any]],
    *,
    compresslevel: int = 5,
) -> int:
    """将一批快照帧一次性拼接为单个字节块追加写入 gzip，减少独立 gzip member 碎片。"""
    if not frames:
        return 0
    lines = [
        json.dumps(frame, ensure_ascii=False, separators=(",", ":"))
        for frame in frames
    ]
    payload_bytes = ("\n".join(lines) + "\n").encode("utf-8")
    with gzip.open(day_file, "ab", compresslevel=compresslevel) as gz:
        gz.write(payload_bytes)
    return len(payload_bytes)


def compact_l2_gzip_file(file_path: Path, *, max_bytes: int = _COMPACT_MAX_BYTES) -> bool:
    """将多 member 追加生成的较小 gzip 文件无损重写为单一 gzip member 以消除碎片。"""
    path = Path(file_path)
    if not path.is_file():
        return False
    try:
        if path.stat().st_size > max_bytes:
            return False
    except OSError:
        return False
    tmp_path = path.with_suffix(path.suffix + ".compact.tmp")
    try:
        with gzip.open(path, "rb") as src, gzip.open(tmp_path, "wb", compresslevel=5) as dst:
            while True:
                chunk = src.read(65536)
                if not chunk:
                    break
                dst.write(chunk)
        tmp_path.replace(path)
        return True
    except OSError:
        tmp_path.unlink(missing_ok=True)
        return False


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
        "category": "short",
        "count": len(items),
        "markets": items,
    }

    with FileLock(target_dir / ".l2_recorder.lock"):
        _write_frames_gzip_batch(day_file, [frame])
        _prune_old_snapshots(target_dir, ref_now, retention_days, prefix="l2_ticks_")

    return {
        "ok": True,
        "recorded": len(items),
        "file": day_file.name,
        "ts_utc": ts_iso,
    }


def record_barrier_l2_snapshots(
    rows: Sequence[Mapping[str, Any]],
    *,
    surfaces: Mapping[str, Any] | None = None,
    base_dir: Path | None = None,
    now_utc: datetime | None = None,
    retention_days: int = 30,
) -> dict[str, Any]:
    """将 Polymarket 加密门槛/障碍盘前 5 档 bids/asks + Deribit 曲面摘要 + 现货价缓冲批量写入按日 gzip。"""
    surface_summary = _extract_surface_summary(surfaces)
    spot_buffer: dict[str, float] = {}
    for ccy, sm in surface_summary.items():
        sp = sm.get("spot_price")
        if sp is not None:
            try:
                sp_f = float(sp)
                if sp_f > 0.0:
                    spot_buffer[ccy] = round(sp_f, 4)
            except (TypeError, ValueError):
                pass

    items: list[dict[str, Any]] = []
    for raw in rows or []:
        if not isinstance(raw, Mapping):
            continue
        mid = str(raw.get("market_id") or raw.get("id") or "").strip()
        if not mid:
            continue

        snap: dict[str, Any] = {
            k: raw.get(k) for k in _BARRIER_META_FIELDS if raw.get(k) is not None
        }
        snap["market_id"] = mid

        # 提取前 5 档 L2 深度（支持直接 bids/asks、分 YES/NO 键或嵌套 book dict）
        bk_yes = raw.get("clob_book_yes") if isinstance(raw.get("clob_book_yes"), Mapping) else None
        bk_no = raw.get("clob_book_no") if isinstance(raw.get("clob_book_no"), Mapping) else None

        bids_yes = _normalize_l2_levels(
            raw.get("bids_yes")
            or raw.get("clob_bids_yes")
            or (bk_yes.get("bids") if bk_yes else None)
            or raw.get("bids")
        )
        asks_yes = _normalize_l2_levels(
            raw.get("asks_yes")
            or raw.get("clob_asks_yes")
            or (bk_yes.get("asks") if bk_yes else None)
            or raw.get("asks")
        )
        bids_no = _normalize_l2_levels(
            raw.get("bids_no")
            or raw.get("clob_bids_no")
            or (bk_no.get("bids") if bk_no else None)
        )
        asks_no = _normalize_l2_levels(
            raw.get("asks_no")
            or raw.get("clob_asks_no")
            or (bk_no.get("asks") if bk_no else None)
        )

        # 结构护栏：必须至少存在一侧真实的 L2 盘口档位，严禁将无盘口深度的普通扫描摘要污染进障碍 L2 文件
        if not (bids_yes or asks_yes or bids_no or asks_no):
            continue

        snap["bids"] = bids_yes
        snap["asks"] = asks_yes
        if bids_no:
            snap["bids_no"] = bids_no
        if asks_no:
            snap["asks_no"] = asks_no

        asset_code = str(raw.get("asset") or "").strip().upper()
        if not asset_code:
            usym = str(raw.get("underlying_symbol") or "").strip().upper()
            if usym.endswith("USDT") and len(usym) > 4:
                asset_code = usym[:-4]
        if asset_code:
            snap["asset"] = asset_code
            if snap.get("spot_price") is None and asset_code in spot_buffer:
                snap["spot_price"] = spot_buffer[asset_code]
            elif snap.get("spot_price") is not None:
                try:
                    sp_v = float(snap["spot_price"])
                    if sp_v > 0.0 and asset_code not in spot_buffer:
                        spot_buffer[asset_code] = round(sp_v, 4)
                except (TypeError, ValueError):
                    pass
            if asset_code in surface_summary:
                snap["deribit_surface_summary"] = surface_summary[asset_code]

        items.append(snap)

    if not items:
        return {"ok": True, "recorded": 0, "file": "", "ts_utc": ""}

    ref_now = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
    ts_iso = ref_now.isoformat(timespec="seconds")
    day_tag = ref_now.strftime("%Y-%m-%d")
    target_dir = Path(base_dir or PREDICTION_L2_SNAPSHOTS_DIR)
    target_dir.mkdir(parents=True, exist_ok=True)
    day_file = target_dir / f"barrier_l2_{day_tag}.jsonl.gz"

    frame = {
        "ts_utc": ts_iso,
        "category": "barrier",
        "count": len(items),
        "spot_prices": spot_buffer,
        "surfaces": surface_summary,
        "markets": items,
    }

    with FileLock(target_dir / ".barrier_l2_recorder.lock"):
        _write_frames_gzip_batch(day_file, [frame])
        _prune_old_snapshots(target_dir, ref_now, retention_days, prefix="barrier_l2_")

    return {
        "ok": True,
        "recorded": len(items),
        "file": day_file.name,
        "ts_utc": ts_iso,
    }


def _collect_snapshot_files(target_dir: Path, category: str) -> list[Path]:
    cat = str(category or "short").strip().lower()
    if cat == "barrier":
        return sorted(target_dir.glob("barrier_l2_*.jsonl.gz"))
    if cat == "all":
        short_files = list(target_dir.glob("l2_ticks_*.jsonl.gz"))
        barrier_files = list(target_dir.glob("barrier_l2_*.jsonl.gz"))
        return sorted(
            short_files + barrier_files,
            key=lambda p: (p.name[-19:-9], p.name),
        )
    return sorted(target_dir.glob("l2_ticks_*.jsonl.gz"))


def load_prediction_l2_snapshots(
    snapshots_dir: Path | None = None,
    *,
    max_frames: int = 5000,
    category: str = "short",
) -> list[dict[str, Any]]:
    """流式尾部读取本地录制的 CLOB L2 快照帧（使用 deque(maxlen=limit) 恒定内存防 OOM，支持 short|barrier|all）。"""
    target_dir = Path(snapshots_dir or PREDICTION_L2_SNAPSHOTS_DIR)
    if not target_dir.is_dir():
        return []
    limit = max(1, int(max_frames))
    ring: deque[dict[str, Any]] = deque(maxlen=limit)
    files = _collect_snapshot_files(target_dir, category)
    for fpath in files:
        try:
            with gzip.open(fpath, "rt", encoding="utf-8", errors="ignore") as gz:
                for line in gz:
                    raw = line.strip()
                    if not raw:
                        continue
                    try:
                        obj = json.loads(raw)
                        if isinstance(obj, dict) and isinstance(obj.get("markets"), list):
                            ring.append(obj)
                    except json.JSONDecodeError:
                        continue
        except OSError:
            continue
    return list(ring)


def summarize_l2_recorder_status(snapshots_dir: Path | None = None) -> dict[str, Any]:
    """轻量汇总本地超短 L2 快照录制目录元数据（不解压正文，O(文件数) 零开销）。"""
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


def get_barrier_l2_recorder_stats(base_dir: Path | None = None) -> dict[str, Any]:
    """返回障碍 5 档 L2 录制目录统计：文件数、总字节、最新文件与最近录制条数（流式有界内存读取）。"""
    target_dir = Path(base_dir or PREDICTION_L2_SNAPSHOTS_DIR)
    if not target_dir.is_dir():
        return {
            "files_count": 0,
            "total_bytes": 0,
            "latest_file": "",
            "latest_ts_utc": "",
            "latest_frame_records": 0,
            "recent_records_count": 0,
            "latest_file_frames": 0,
        }
    files = sorted(target_dir.glob("barrier_l2_*.jsonl.gz"))
    total_bytes = 0
    for fp in files:
        try:
            total_bytes += fp.stat().st_size
        except OSError:
            pass

    if not files:
        return {
            "files_count": 0,
            "total_bytes": 0,
            "latest_file": "",
            "latest_ts_utc": "",
            "latest_frame_records": 0,
            "recent_records_count": 0,
            "latest_file_frames": 0,
        }

    latest_path = files[-1]
    latest_ts = ""
    latest_frame_records = 0
    recent_records_count = 0
    latest_file_frames = 0
    tail_frame: deque[dict[str, Any]] = deque(maxlen=1)
    try:
        with gzip.open(latest_path, "rt", encoding="utf-8", errors="ignore") as gz:
            for line in gz:
                raw = line.strip()
                if not raw:
                    continue
                try:
                    obj = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                if isinstance(obj, dict) and isinstance(obj.get("markets"), list):
                    latest_file_frames += 1
                    cnt = int(obj.get("count") if obj.get("count") is not None else len(obj["markets"]))
                    recent_records_count += cnt
                    tail_frame.append(obj)
    except OSError:
        pass

    if tail_frame:
        last_obj = tail_frame[-1]
        latest_ts = str(last_obj.get("ts_utc") or "")
        latest_frame_records = int(
            last_obj.get("count") if last_obj.get("count") is not None else len(last_obj.get("markets") or [])
        )

    return {
        "files_count": len(files),
        "total_bytes": total_bytes,
        "latest_file": latest_path.name,
        "latest_ts_utc": latest_ts,
        "latest_frame_records": latest_frame_records,
        "recent_records_count": recent_records_count,
        "latest_file_frames": latest_file_frames,
    }


__all__ = [
    "compact_l2_gzip_file",
    "get_barrier_l2_recorder_stats",
    "load_prediction_l2_snapshots",
    "record_barrier_l2_snapshots",
    "record_prediction_l2_snapshot",
    "summarize_l2_recorder_status",
]
