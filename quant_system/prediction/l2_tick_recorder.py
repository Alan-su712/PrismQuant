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
import math
from collections import deque
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from quant_system.io_utils import FileLock
from quant_system.paths import PREDICTION_L2_SNAPSHOTS_DIR

_SOURCE_FIELDS = (
    "event_id", "condition_id", "venue", "clob_token_yes", "clob_token_no",
    "decision_ts", "observed_ts", "event_verified", "price_verified", "price_source",
    "price_close_ms", "price_received_ms", "book_source",
)

_SNAPSHOT_FIELDS: tuple[str, ...] = (
    *_SOURCE_FIELDS,
    "is_crypto_short", "window_started", "action", "book_verified", "book_ts", "book_received_ts",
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


def replay_fields(row: Mapping[str, Any]) -> dict[str, Any]:
    """按字段读取，拒绝把额外缓存、模型或其它原始对象带入回放。"""
    return {k: row[k] for k in _SNAPSHOT_FIELDS
            if type(row.get(k)) in (str, int, float, bool) and
            (type(row[k]) is not float or math.isfinite(row[k]))}


def recorded_books(row: Mapping[str, Any], when: datetime, *, short: bool = False) -> dict[str, Any] | None:
    from quant_system.engine.paper_validation import evidence_time
    from quant_system.prediction.polymarket_client import snapshot_book, visible_book

    if short and "_ts_utc" in row:
        try:
            if evidence_time(row["_ts_utc"]) != when:
                return None
        except (TypeError, ValueError, OverflowError):
            return None
    if short and (row.get("is_crypto_short", True) is not True or row.get("window_started", True) is not True):
        return None
    decision = row.get("decision_ts", when.timestamp())
    if type(decision) not in (int, float) or not 0 < decision <= when.timestamp():
        return None
    for name, scale in (("observed_ts", 1), ("price_close_ms", 1000), ("price_received_ms", 1000)):
        value = row.get(name)
        if value is not None and (type(value) not in (float, int) or not 0 < value <= decision * scale):
            return None
    if row.get("clob_token_yes") and row["clob_token_yes"] == row.get("clob_token_no"):
        return None
    books = {}
    for side in ("yes", "no"):
        key = "clob_book_" + side
        if row.get(key) is None:
            continue
        token = row.get("clob_token_" + side)
        if not isinstance(token, str) or not token.strip():
            return None
        book = snapshot_book(visible_book(row[key], token, row.get("condition_id"), when))
        if not book or any(book.get(k) is not None and book[k] > decision for k in ("book_ts", "book_received_ts")):
            return None
        if any(row.get(f"clob_best_{name}_{side}", book["best_" + name]) != book["best_" + name]
               for name in ("bid", "ask")):
            return None
        books[key] = book
    if not short:
        return books
    # 顶层时标属于选中的方向。观望行可以没有选定盘口，不能覆盖逐方向原始证据。
    action = row.get("action")
    if action not in (None, "PASS", "BET_YES", "BET_NO"):
        return None
    side = {"BET_YES": "yes", "BET_NO": "no"}.get(action)
    if (side or row.get("book_verified") is True
            or any(row.get(k) is not None for k in ("book_ts", "book_received_ts"))):
        chosen = books.get("clob_book_" + (side or "yes"))
        if (not chosen or row.get("book_verified") is not True or not chosen["book_verified"]
                or any(type(row.get(k)) not in (int, float) or row[k] != chosen[k]
                       for k in ("book_ts", "book_received_ts"))):
            return None
    return books


def replay_row(row: Mapping[str, Any], stamp: str) -> dict[str, Any]:
    """只留已核对的有界档位。无证据的行仍占一帧，禁止跨过缺口撮合。"""
    from quant_system.engine.paper_validation import evidence_time

    fields = replay_fields(row)
    try:
        books = recorded_books(row, evidence_time(stamp), short=True)
    except (ValueError, TypeError, OverflowError, OSError):
        books = None
    return {**fields, **(books or {}), "_ts_utc": stamp}


class ReplaySeries(dict):
    """保留逐行状态，缺席的市场仅在重新出现时插入断点。"""

    def __init__(self):
        super().__init__()
        self.line_count = 0
        self.last_seen = {}
        self.bad_lines = 0
        self.last_bad_line = 0
        self.limits = set()


def _exact_float(text: str) -> float:
    value = float(text)
    if not math.isfinite(value) or Decimal(text) != Decimal(str(value)):
        raise ValueError("快照精度超出可验证范围")
    return value


def append_replay_line(series: ReplaySeries, line, *, max_markets=math.inf, max_frames=math.inf):
    """两条回放入口共用一份校验。坏帧切断挂单，绝不让后来的价格跨帧成交。"""
    def unique(pairs):
        data = dict(pairs)
        if len(data) != len(pairs):
            raise ValueError("快照有重复字段")
        return data

    series.line_count += 1
    try:
        obj = json.loads(line, object_pairs_hook=unique, parse_float=_exact_float, parse_constant=_exact_float)
        rows = obj["markets"]
        ids = [row["market_id"] for row in rows]
        if (not isinstance(rows, list) or not rows or obj.get("category", "short") != "short"
                or type(obj.get("count", len(rows))) is not int or obj.get("count", len(rows)) != len(rows)
                or not all(isinstance(mid, str) and mid and mid == mid.strip() for mid in ids)
                or len(set(ids)) != len(ids) or not isinstance(obj["ts_utc"], str)):
            raise ValueError("快照不完整")
    except (KeyError, ValueError, TypeError, RecursionError, InvalidOperation, OverflowError):
        series.bad_lines += 1
        series.last_bad_line = series.line_count
        return
    for mid, row in zip(ids, rows):
        if set(row) == {"market_id"} and mid not in series:
            series.bad_lines += 1
            continue
        if mid not in series and len(series) >= max_markets:
            series.limits.add("markets")
            continue
        bucket = series.setdefault(mid, [])
        if len(bucket) >= max_frames:
            series.limits.add("frames_per_market")
            continue
        frame = replay_row(row, obj["ts_utc"])
        if bucket and series.last_seen[mid] != series.line_count - 1:
            frame["_gap_before"] = "bad_line" if series.last_seen[mid] < series.last_bad_line else "missing"
        bucket.append(frame)
        series.last_seen[mid] = series.line_count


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
        if px is None or sz is None or not 0 < px < 1 or not 0 < sz < math.inf:
            continue
        out.append({"price": px, "size": sz})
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
    if now is not None and now.utcoffset() is None:
        raise ValueError("快照时刻缺少时区")
    ref_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    items: list[dict[str, Any]] = []
    recorded = 0
    for r in rows or []:
        if not isinstance(r, dict) or r.get("is_crypto_short") is not True:
            continue
        mid = r.get("market_id")
        if not isinstance(mid, str) or not mid.strip():
            continue
        books = recorded_books(r, ref_now, short=True) if r.get("book_source") == "CLOB_L2" else None
        if books is None:
            # 只留断点标识，不写入任何无效盘口或未来值。
            items.append({"market_id": mid})
            continue
        items.append({**replay_fields(r), **books})
        recorded += 1

    target_dir = Path(snapshots_dir or PREDICTION_L2_SNAPSHOTS_DIR)
    if not recorded and not target_dir.is_dir():
        return {"ok": True, "recorded": 0, "file": "", "ts_utc": ""}

    ts_iso = ref_now.isoformat(timespec="microseconds")
    day_tag = ref_now.strftime("%Y-%m-%d")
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
        "recorded": recorded,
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
    if now_utc is not None and now_utc.utcoffset() is None:
        raise ValueError("快照时刻缺少时区")
    ref_now = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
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

        books = recorded_books(raw, ref_now)
        if books is None:
            continue
        snap: dict[str, Any] = {k: raw[k] for k in (*_BARRIER_META_FIELDS, *_SOURCE_FIELDS)
                                 if type(raw.get(k)) in (str, int, float, bool)}
        for key, book in books.items():
            snap[key] = {**book, "asks": book["asks"][:5], "bids": book["bids"][:5]}
        snap["market_id"] = mid

        # 提取前 5 档 L2 深度（支持直接 bids/asks、分 YES/NO 键或嵌套 book dict）
        bk_yes = books.get("clob_book_yes")
        bk_no = books.get("clob_book_no")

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
        if ((bk_yes and (bids_yes != bk_yes["bids"][:5] or asks_yes != bk_yes["asks"][:5]))
                or (bk_no and (bids_no != bk_no["bids"][:5] or asks_no != bk_no["asks"][:5]))):
            continue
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

    ts_iso = ref_now.isoformat(timespec="microseconds")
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
                            if obj.get("category") == "short":
                                valid = [r for r in obj["markets"] if isinstance(r, dict) and len(r) > 1]
                                if not valid:
                                    continue
                                obj.update(markets=valid, count=len(valid))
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
