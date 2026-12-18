"""EDFS 四道硬熔断器、双轨留出集气隙锁与防换皮谱系校验（支持进程重启持久化）。"""

from __future__ import annotations

import csv
import glob as glob_mod
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import tempfile
import threading
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

from quant_system.research_os.edfs.ledger import TrialLedgerStore, compute_effective_n_weight
from quant_system.research_os.edfs.models import (
    AirGapMode,
    CircuitBreakerTrippedError,
    DuplicateTrialIdError,
    FunnelStage,
    HoldoutAirGapError,
    HypothesisTask,
    SchedulerState,
    TrialStatus,
    canonical_code_fingerprint,
    extract_canonical_unit_fingerprints,
    reentrant_file_lock,
    validate_hypothesis_task_strict,
    validate_strict_panel_structure,
)
from quant_system.research_os.edfs.policy import EDFSPolicy

_EVIDENCE_SECRET: bytes = secrets.token_bytes(32)
_MIN_EPOCH_SEC = 946_684_800.0        # 2000-01-01T00:00:00Z
_MAX_EPOCH_SEC = 4_102_444_800.0      # 2100-01-01T00:00:00Z
_DATE_FLEX_RE = re.compile(r"^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})(?:$|[T\sZz])")
_US_EU_DATE_RE = re.compile(
    r"^(\d{1,2})[-/.](\d{1,2})[-/.](\d{4})(?:$|[T\s](\d{1,2}:\d{2}(?::\d{2}(?:\.\d+)?)?)?\s*([Zz]|[+-]\d{2}:?\d{2})?$)"
)
_COMPACT_DATE_RE = re.compile(r"^(20\d{2})(\d{2})(\d{2})$")
_ISO_TZ_RE = re.compile(r"^\d{4}-\d{1,2}-\d{1,2}[T\s]\d{1,2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:[Zz]|[+-]\d{2}:?\d{2})?$")
_NAMED_MONTH_FMTS = (
    "%b %d, %Y",
    "%B %d, %Y",
    "%d-%b-%Y",
    "%d %b %Y",
    "%Y-%b-%d",
    "%d-%B-%Y",
    "%d %B %Y",
)
_TIME_COL_TOKENS = frozenset({
    "t",
    "ts",
    "dt",
    "date",
    "day",
    "time",
    "timestamp",
    "datetime",
    "epoch",
    "open_time",
    "close_time",
    "bar_time",
    "created",
    "updated",
    "utc",
})
_TIME_COL_SUBSTRS = ("date", "time", "epoch", "timestamp", "datetime", "_ts", "ts_", "dt_")
_DEFAULT_FORBIDDEN_MARKERS = ("holdout", "2025_sealed", "holdout_2025", "sealed_oos")


@dataclass(frozen=True)
class VerifiedDataset:
    """不可伪造的受控只读实数据句柄（作为 evaluator 唯一数据入口，持有经扫描验证的文件集合或面板引用）。"""

    source_kind: str  # "panel" | "file"
    max_utc_date: date
    source_fingerprint: str
    data_path: str | None = None
    resolved_files: tuple[Path, ...] = ()
    _signature: str = ""
    _panel_ref: Any = field(default=None, repr=False, compare=False)
    _snapshot_map: Mapping[Path, Path] | None = field(default=None, repr=False, compare=False)
    _sandbox_view: bool = field(default=False, repr=False, compare=False)

    def verify_integrity(self, *, forbidden_markers: Sequence[str] = _DEFAULT_FORBIDDEN_MARKERS) -> date:
        """校验签名合法性及实时文件/面板未遭 TOCTOU 篡改，返回最新验证后的最大 UTC 日期。"""
        if self._sandbox_view:
            if self.source_kind == "file":
                if not self.resolved_files or not self._snapshot_map:
                    raise HoldoutAirGapError("沙箱只读快照 VerifiedDataset 缺少授权文件映射")
                return self.max_utc_date
            if self.source_kind == "panel":
                if self._panel_ref is None:
                    raise HoldoutAirGapError("沙箱面板 VerifiedDataset 缺少底层面板数据")
                return self.max_utc_date
            raise HoldoutAirGapError(f"未知 VerifiedDataset source_kind: {self.source_kind!r}")
        _assert_valid_evidence(self)
        if self.source_kind == "file":
            if not self.data_path:
                raise HoldoutAirGapError("文件型 VerifiedDataset 缺少 data_path")
            _check_forbidden_markers(self.data_path, forbidden_markers)
            cur_files = tuple(_resolve_existing_data_files(self.data_path))
            if not cur_files:
                raise HoldoutAirGapError(f"VerifiedDataset 关联的数据文件已不存在: {self.data_path}")
            for cf in cur_files:
                _check_forbidden_markers(cf, forbidden_markers)
            cur_fp = _compute_files_fingerprint(cur_files)
            if cur_files != self.resolved_files or cur_fp != self.source_fingerprint:
                new_dt, _ = scan_data_path_max_utc_date(self.data_path, forbidden_markers=forbidden_markers)
                if new_dt > self.max_utc_date:
                    raise HoldoutAirGapError(
                        f"VerifiedDataset 底层文件已发生篡改且最新日期 {new_dt.isoformat()} 超出签发上界 {self.max_utc_date.isoformat()}"
                    )
                return new_dt
            return self.max_utc_date
        if self.source_kind == "panel":
            if self._panel_ref is None:
                raise HoldoutAirGapError("面板型 VerifiedDataset 缺少底层面板对象引用")
            cur_fp = _compute_panel_fingerprint(self._panel_ref)
            if cur_fp != self.source_fingerprint:
                new_dt = extract_panel_max_utc_date(self._panel_ref)
                if new_dt > self.max_utc_date:
                    raise HoldoutAirGapError(
                        f"VerifiedDataset 底层面板已发生篡改且最新日期 {new_dt.isoformat()} 超出签发上界 {self.max_utc_date.isoformat()}"
                    )
                return new_dt
            return self.max_utc_date
        raise HoldoutAirGapError(f"未知 VerifiedDataset source_kind: {self.source_kind!r}")

    def _resolve_authorized_file(self, path: Path | str | None = None) -> Path:
        self.verify_integrity()
        if self.source_kind != "file" or not self.resolved_files:
            raise HoldoutAirGapError("当前 VerifiedDataset 非文件句柄，禁止以文件方式打开")
        if path is None:
            if len(self.resolved_files) != 1:
                raise HoldoutAirGapError(
                    f"VerifiedDataset 包含 {len(self.resolved_files)} 个文件，调用 open/read 必须显式指定授权路径"
                )
            logical = self.resolved_files[0]
        else:
            cand = Path(path).resolve()
            if self._snapshot_map and cand in self._snapshot_map.values():
                return cand
            if cand not in self.resolved_files:
                raise HoldoutAirGapError(f"路径不在 VerifiedDataset 授权文件集合内，拒绝打开: {cand}")
            logical = cand
        if self._snapshot_map is not None:
            mapped = self._snapshot_map.get(logical)
            if mapped is None:
                raise HoldoutAirGapError(f"路径缺少受控只读快照映射，拒绝打开: {logical}")
            return mapped
        return logical

    @property
    def primary_path(self) -> Path:
        return self._resolve_authorized_file(None)

    def open(self, path: Path | str | None = None, *, mode: str = "r", encoding: str | None = "utf-8") -> Any:
        if any(ch in mode for ch in ("w", "a", "x", "+")):
            raise HoldoutAirGapError(f"VerifiedDataset 仅允许只读模式打开，拒绝模式 {mode!r}")
        target = self._resolve_authorized_file(path)
        if "b" in mode:
            return target.open(mode)
        return target.open(mode, encoding=encoding, newline="")

    def read_text(self, path: Path | str | None = None, *, encoding: str = "utf-8") -> str:
        target = self._resolve_authorized_file(path)
        return target.read_text(encoding=encoding)

    def read_csv_rows(self, path: Path | str | None = None, *, encoding: str = "utf-8-sig") -> list[dict[str, str]]:
        target = self._resolve_authorized_file(path)
        with target.open("r", encoding=encoding, newline="") as fh:
            return [dict(row) for row in csv.DictReader(fh)]

    def get_panel(self) -> Mapping[str, Sequence[Mapping[str, Any]]]:
        self.verify_integrity()
        if self.source_kind != "panel" or self._panel_ref is None:
            raise HoldoutAirGapError("当前 VerifiedDataset 非面板句柄，无法调用 get_panel()")
        return self._panel_ref


# 向后兼容别名
VerifiedDataEvidence = VerifiedDataset


def _sign_evidence_fields(
    source_kind: str,
    max_utc_date: date,
    source_fingerprint: str,
    data_path: str | None,
    resolved_files: tuple[Path, ...] = (),
) -> str:
    files_str = ";".join(str(p) for p in resolved_files)
    msg = f"{source_kind}|{max_utc_date.isoformat()}|{source_fingerprint}|{data_path or ''}|{files_str}".encode("utf-8")
    return hmac.new(_EVIDENCE_SECRET, msg, hashlib.sha256).hexdigest()


def _issue_verified_evidence(
    *,
    source_kind: str,
    max_utc_date: date,
    source_fingerprint: str,
    data_path: str | None = None,
    resolved_files: tuple[Path, ...] = (),
    panel_ref: Any = None,
) -> VerifiedDataset:
    sig = _sign_evidence_fields(source_kind, max_utc_date, source_fingerprint, data_path, resolved_files)
    return VerifiedDataset(
        source_kind=source_kind,
        max_utc_date=max_utc_date,
        source_fingerprint=source_fingerprint,
        data_path=data_path,
        resolved_files=resolved_files,
        _signature=sig,
        _panel_ref=panel_ref,
    )


def _assert_valid_evidence(ev: Any) -> VerifiedDataset:
    if not isinstance(ev, VerifiedDataset) or ev._sandbox_view:
        raise HoldoutAirGapError("非法的实数据气隙证明对象（拒绝沙箱自报视图或未签发对象）")
    expected = _sign_evidence_fields(
        ev.source_kind,
        ev.max_utc_date,
        ev.source_fingerprint,
        ev.data_path,
        ev.resolved_files,
    )
    if not ev._signature or not hmac.compare_digest(ev._signature, expected):
        raise HoldoutAirGapError("检测到伪造或未经受信任扫描签发的 VerifiedDataset，拒绝放行")
    return ev


def _utc_today_str(now_utc: datetime | None = None) -> str:
    dt = now_utc or datetime.now(timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%d")


def _is_time_like_column(col_name: str) -> bool:
    low = str(col_name or "").strip().lower()
    if not low:
        return False
    if low in _TIME_COL_TOKENS:
        return True
    parts = [p for p in re.split(r"[^a-z0-9]+", low) if p]
    if any(p in _TIME_COL_TOKENS for p in parts):
        return True
    return any(sub in low for sub in _TIME_COL_SUBSTRS)


def _parse_epoch_number_to_utc_date(val: float, *, allow_seconds: bool = True) -> date | None:
    """将 2000~2100 范围内的 Unix epoch（秒/毫秒/微秒/纳秒）解析为 UTC date。"""
    if not math.isfinite(val) or val <= 0.0:
        return None
    sec: float | None = None
    if _MIN_EPOCH_SEC * 1e9 <= val <= _MAX_EPOCH_SEC * 1e9:
        sec = val / 1e9
    elif _MIN_EPOCH_SEC * 1e6 <= val <= _MAX_EPOCH_SEC * 1e6:
        sec = val / 1e6
    elif _MIN_EPOCH_SEC * 1e3 <= val <= _MAX_EPOCH_SEC * 1e3:
        sec = val / 1e3
    elif allow_seconds and _MIN_EPOCH_SEC <= val <= _MAX_EPOCH_SEC:
        sec = val
    if sec is None:
        return None
    try:
        return datetime.fromtimestamp(sec, tz=timezone.utc).date()
    except (OverflowError, OSError, ValueError):
        return None


def _parse_text_date_to_utc_date(text: str, *, allow_compact: bool = True) -> date | None:
    """严格将各类日期（ISO / US MM/DD/YYYY / EU DD/MM/YYYY / 英文月份 / 带时区 ISO）统一换算为 UTC date。"""
    s = str(text or "").strip().lstrip("\ufeff")
    if len(s) < 8:
        return None
    # 1) 带时间/时区的 ISO 字符串优先用 datetime.fromisoformat 换算到 UTC（如 2024-12-31T20:00:00-08:00 -> 2025-01-01）
    if _ISO_TZ_RE.match(s):
        norm = s[:-1] + "+00:00" if s[-1] in ("Z", "z") else s
        try:
            dt = datetime.fromisoformat(norm)
            if dt.tzinfo is not None:
                return dt.astimezone(timezone.utc).date()
            return dt.date()
        except ValueError:
            pass
    # 2) 兼容 YYYY-MM-DD[Z], YYYY/MM/DD, YYYY.MM.DD, YYYY-M-D
    m = _DATE_FLEX_RE.match(s)
    if m:
        try:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            return None
    # 3) 兼容 US/EU 日期：MM/DD/YYYY (如 06/02/2025)、DD/MM/YYYY (如 15/06/2025)、支持可选时间与时区偏移
    mu = _US_EU_DATE_RE.match(s)
    if mu:
        p1, p2, yr = int(mu.group(1)), int(mu.group(2)), int(mu.group(3))
        if 1900 <= yr <= 2100:
            if p1 > 12 and 1 <= p2 <= 12:
                mon, day = p2, p1
            elif p2 > 12 and 1 <= p1 <= 12:
                mon, day = p1, p2
            elif 1 <= p1 <= 12 and 1 <= p2 <= 31:
                mon, day = p1, p2  # 美股/金融 CSV 标准 US MM/DD/YYYY（如 06/02/2025 -> 2025-06-02）
            else:
                mon, day = 0, 0
            if mon:
                try:
                    base_d = date(yr, mon, day)
                except ValueError:
                    return None
                time_part = mu.group(4)
                tz_part = mu.group(5)
                if time_part:
                    t_norm = f"0{time_part}" if len(time_part.split(":", 1)[0]) == 1 else time_part
                    iso_cand = f"{base_d.isoformat()}T{t_norm}"
                    if tz_part:
                        iso_cand += "+00:00" if tz_part in ("Z", "z") else tz_part
                    try:
                        dt_u = datetime.fromisoformat(iso_cand)
                        return dt_u.astimezone(timezone.utc).date() if dt_u.tzinfo is not None else dt_u.date()
                    except ValueError:
                        return None
                return base_d
    # 4) 兼容英文月份日期（如 Jun 02, 2025 / 02-Jun-2025 / 2025-Jun-02）
    if any(ch.isalpha() for ch in s):
        for fmt in _NAMED_MONTH_FMTS:
            try:
                return datetime.strptime(s, fmt).date()
            except ValueError:
                continue
    # 5) 兼容紧缩 8 位日期 YYYYMMDD（仅时间列或显式允许时启用，绝不误判非时间数值列）
    if allow_compact:
        mc = _COMPACT_DATE_RE.match(s)
        if mc:
            try:
                return date(int(mc.group(1)), int(mc.group(2)), int(mc.group(3)))
            except ValueError:
                return None
    return None


def _parse_strict_iso_or_utc_date(raw_text: Any, *, field_name: str) -> date:
    """严格解析任务元数据日期字段（支持 YYYY-MM-DD 或带时区 ISO 时间戳换算 UTC），严禁 [:10] 截断掩盖跨日时区偏移。"""
    s = str(raw_text or "").strip().lstrip("\ufeff")
    if not s:
        raise HoldoutAirGapError(f"非法 {field_name}: {raw_text!r}，无法通过气隙锁校验")
    if len(s) == 10:
        try:
            return date.fromisoformat(s)
        except ValueError as exc:
            raise HoldoutAirGapError(f"非法 {field_name}: {raw_text!r}，无法通过气隙锁校验") from exc
    norm = s[:-1] + "+00:00" if s[-1] in ("Z", "z") else s
    try:
        dt = datetime.fromisoformat(norm)
        return dt.astimezone(timezone.utc).date() if dt.tzinfo is not None else dt.date()
    except ValueError as exc:
        raise HoldoutAirGapError(f"非法 {field_name}: {raw_text!r}，无法通过气隙锁校验") from exc


def _parse_bar_timestamp_to_utc_date(raw_val: Any) -> date | None:
    """将单根 bar 的时间戳（秒/毫秒/微秒/纳秒 UTC epoch 或 ISO 字符串）规范解析为 UTC date。"""
    if raw_val is None or isinstance(raw_val, bool):
        return None
    if isinstance(raw_val, datetime):
        return raw_val.astimezone(timezone.utc).date() if raw_val.tzinfo else raw_val.replace(tzinfo=timezone.utc).date()
    if isinstance(raw_val, date):
        return raw_val
    if isinstance(raw_val, (int, float)):
        return _parse_epoch_number_to_utc_date(float(raw_val), allow_seconds=True)
    text = str(raw_val).strip()
    if not text:
        return None
    dt_txt = _parse_text_date_to_utc_date(text)
    if dt_txt is not None:
        return dt_txt
    try:
        num = float(text)
        return _parse_epoch_number_to_utc_date(num, allow_seconds=True)
    except ValueError:
        return None


def _compute_panel_fingerprint(panel_by_sym: Mapping[str, Sequence[Mapping[str, Any]]]) -> str:
    # 零魔术方法前置校验：严禁 repr()/str()/Mapping 子类在父进程触发任意代码
    clean_panel = validate_strict_panel_structure(panel_by_sym, clone_for_json=True)
    assert clean_panel is not None
    h = hashlib.sha256()
    for sym in sorted(clean_panel.keys()):
        bars = clean_panel[sym]
        h.update(f"{sym}:{len(bars)};".encode("utf-8"))
        for b in bars:
            h.update(json.dumps(b, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8"))
    return h.hexdigest()[:24]


def extract_panel_max_utc_date(panel_by_sym: Mapping[str, Sequence[Mapping[str, Any]]]) -> date:
    """扫描面板所有标的每根 bar 的全部键值真实时间戳（零魔术方法前置校验 + 时间列 fail-closed + 非时间键防 10 位成交量误判）。"""
    validate_strict_panel_structure(panel_by_sym, clone_for_json=False)
    max_dt: date | None = None
    for bars in dict.values(panel_by_sym):  # type: ignore[arg-type]
        for b in bars:
            for k, v in dict.items(b):
                tv = type(v)
                if tv is type(None) or tv is bool or (tv is str and v == ""):
                    continue
                dt: date | None = None
                if _is_time_like_column(k):
                    if (tv is int or tv is float) and float(v) == 0.0:
                        continue
                    dt = _parse_bar_timestamp_to_utc_date(v)
                    if dt is None:
                        raise HoldoutAirGapError(
                            f"面板时间字段 {k!r} 包含无法解析的日期/时间值，fail-closed 拒绝放行"
                        )
                elif tv is datetime or tv is date:
                    dt = _parse_bar_timestamp_to_utc_date(v)
                elif tv is int or tv is float:
                    # 非时间列名：仅严查 13~19 位 ms/us/ns epoch，绝不把 10 位 volume/oi_usd 误当 2001 年秒级 epoch！
                    dt = _parse_epoch_number_to_utc_date(float(v), allow_seconds=False)
                elif tv is str:
                    dt = _parse_text_date_to_utc_date(v, allow_compact=False)
                    if dt is None:
                        try:
                            dt = _parse_epoch_number_to_utc_date(float(v.strip()), allow_seconds=False)
                        except ValueError:
                            dt = None
                if dt is not None and (max_dt is None or dt > max_dt):
                    max_dt = dt
    if max_dt is None:
        raise HoldoutAirGapError("面板中未解析到任何有效时间戳，fail-closed 拒绝气隙锁放行")
    return max_dt


def verify_panel_for_air_gap(panel_by_sym: Mapping[str, Sequence[Mapping[str, Any]]]) -> VerifiedDataset:
    """扫描真实内存行情面板的全部时间戳并签发不可伪造且防事后篡改的 VerifiedDataset。"""
    max_dt = extract_panel_max_utc_date(panel_by_sym)
    return _issue_verified_evidence(
        source_kind="panel",
        max_utc_date=max_dt,
        source_fingerprint=_compute_panel_fingerprint(panel_by_sym),
        data_path=None,
        resolved_files=(),
        panel_ref=panel_by_sym,
    )


def _detect_csv_delimiter(sample_line: str) -> str:
    """嗅探 CSV 常见分隔符（支持逗号/分号/Tab），防止分号 CSV 单列拼接漏检日期。"""
    counts = {sep: sample_line.count(sep) for sep in (",", ";", "\t")}
    best_sep, best_cnt = max(counts.items(), key=lambda kv: kv[1])
    return best_sep if best_cnt > 0 else ","


def _is_csv_header_row(row: Sequence[str]) -> bool:
    """判断 CSV 首行是否为表头行（包含非日期、非纯数字的列名文本，如 date,volume,close / ts_ms,close）。"""
    if not row:
        return False
    has_label = False
    for cell in row:
        s = str(cell or "").strip().lstrip("\ufeff")
        if not s:
            continue
        if _parse_text_date_to_utc_date(s, allow_compact=False) is not None:
            return False
        try:
            float(s)
            continue
        except ValueError:
            has_label = True
    return has_label


def _scan_csv_max_utc_date(path: Path) -> date:
    """全列全行扫描 CSV 文件真实内容：
    - 完整识别 ISO / US (MM/DD/YYYY) / EU (DD/MM/YYYY) / 英文月份日期；
    - 时间型列出现任何无法解析的非空日期/时间值一律 fail-closed 抛 HoldoutAirGapError；
    - epoch 数值解析严格限定于时间型列，彻底杜绝将 volume=1000000000 等非时间数值误判为 2001 年 epoch。
    """
    from quant_system.data.pit_guard import OutOfRange, reject_holdout

    try:
        reject_holdout(path)
    except OutOfRange as exc:
        raise HoldoutAirGapError(str(exc)) from exc

    with path.open("r", encoding="utf-8-sig", errors="ignore", newline="") as fh:
        raw_lines = [ln for ln in fh.read().splitlines() if ln.strip()]
    if not raw_lines:
        raise HoldoutAirGapError(f"CSV 文件为空，无法证明日期上界: {path}")

    primary_delim = _detect_csv_delimiter(raw_lines[0])
    parsed_rows: list[list[str]] = []
    for ln in raw_lines:
        row_delim = _detect_csv_delimiter(ln) if (primary_delim not in ln and (";" in ln or "," in ln or "\t" in ln)) else primary_delim
        parsed_rows.append(next(csv.reader([ln], delimiter=row_delim)))

    has_header = _is_csv_header_row(parsed_rows[0])
    max_dt: date | None = None

    if has_header:
        header = [str(c or "").strip().lstrip("\ufeff") for c in parsed_rows[0]]
        time_flags = [_is_time_like_column(c) for c in header]
        data_rows = parsed_rows[1:]
        if not data_rows:
            raise HoldoutAirGapError(f"CSV 文件仅有表头无数据行，无法证明日期上界: {path}")

        for r_i, row in enumerate(data_rows, start=2):
            for idx, cell in enumerate(row):
                s = str(cell or "").strip().lstrip("\ufeff")
                if not s:
                    continue
                is_tcol = time_flags[idx] if idx < len(time_flags) else False
                if is_tcol:
                    # 时间型列：支持全格式文本日期及秒/毫秒/微秒/纳秒 epoch；解析失败必须 fail-closed！
                    dt_t = _parse_text_date_to_utc_date(s, allow_compact=True)
                    if dt_t is None:
                        try:
                            dt_t = _parse_epoch_number_to_utc_date(float(s), allow_seconds=True)
                        except ValueError:
                            dt_t = None
                    if dt_t is None:
                        col_nm = header[idx] if idx < len(header) else f"col_{idx}"
                        raise HoldoutAirGapError(
                            f"CSV 时间列 {col_nm!r} 第 {r_i} 行包含无法解析的日期/时间值 {s!r}，fail-closed 拒绝放行: {path}"
                        )
                    if max_dt is None or dt_t > max_dt:
                        max_dt = dt_t
                else:
                    # 非时间列（如 volume/close）：严禁按 epoch 数值解析！仅检测显式分隔日期文本（如 YYYY-MM-DD / MM/DD/YYYY）
                    dt_txt = _parse_text_date_to_utc_date(s, allow_compact=False)
                    if dt_txt is not None and (max_dt is None or dt_txt > max_dt):
                        max_dt = dt_txt
    else:
        # 无表头模式（如 BOM 无表头 CSV）：扫描显式文本日期列及 13~19 位高精度 epoch，绝不把 10 位成交量当 epoch
        date_col_idxs: set[int] = set()
        for row in parsed_rows:
            for idx, cell in enumerate(row):
                s = str(cell or "").strip().lstrip("\ufeff")
                if s and _parse_text_date_to_utc_date(s, allow_compact=False) is not None:
                    date_col_idxs.add(idx)
        for r_i, row in enumerate(parsed_rows, start=1):
            for idx, cell in enumerate(row):
                s = str(cell or "").strip().lstrip("\ufeff")
                if not s:
                    continue
                if idx in date_col_idxs:
                    dt_t = _parse_text_date_to_utc_date(s, allow_compact=False)
                    if dt_t is None:
                        raise HoldoutAirGapError(
                            f"无表头 CSV 日期列 #{idx} 第 {r_i} 行包含无法解析的日期值 {s!r}，fail-closed 拒绝放行: {path}"
                        )
                    if max_dt is None or dt_t > max_dt:
                        max_dt = dt_t
                elif not date_col_idxs:
                    try:
                        dt_hi = _parse_epoch_number_to_utc_date(float(s), allow_seconds=False)
                    except ValueError:
                        dt_hi = None
                    if dt_hi is not None and (max_dt is None or dt_hi > max_dt):
                        max_dt = dt_hi

    if max_dt is None:
        raise HoldoutAirGapError(f"CSV 文件中未发现任何可证明日期上界的日期或时间戳列，fail-closed 拒绝放行: {path}")
    return max_dt


def _scan_parquet_max_utc_date(path: Path) -> date:
    """全列全行扫描 Parquet 文件真实日期/时间戳上界（UTC 时区对齐、epoch 仅限时间列、时间列解析失败 fail-closed）。"""
    import duckdb

    from quant_system.data.pit_guard import OutOfRange, reject_holdout

    try:
        reject_holdout(path)
    except OutOfRange as exc:
        raise HoldoutAirGapError(str(exc)) from exc

    max_dt: date | None = None
    conn = duckdb.connect()
    try:
        schema = conn.execute("DESCRIBE SELECT * FROM read_parquet(?)", [str(path)]).fetchall()
        for row in schema:
            col_name = str(row[0])
            col_type = str(row[1]).upper()
            qcol = '"' + col_name.replace('"', '""') + '"'
            is_tcol = _is_time_like_column(col_name)

            if "TIMESTAMP WITH TIME ZONE" in col_type or "TIMESTAMPTZ" in col_type:
                val = conn.execute(
                    f"SELECT MAX(CAST(timezone('UTC', {qcol}) AS DATE)) FROM read_parquet(?)",
                    [str(path)],
                ).fetchone()[0]
                dt = _parse_bar_timestamp_to_utc_date(val)
                if dt is not None and (max_dt is None or dt > max_dt):
                    max_dt = dt
            elif "DATE" in col_type or "TIMESTAMP" in col_type:
                val = conn.execute(f"SELECT MAX(CAST({qcol} AS DATE)) FROM read_parquet(?)", [str(path)]).fetchone()[0]
                dt = _parse_bar_timestamp_to_utc_date(val)
                if dt is not None and (max_dt is None or dt > max_dt):
                    max_dt = dt
            elif col_type.startswith("TIME"):
                # 纯时间列（无日期部分），跳过避免 DuckDB CAST(TIME AS DATE) 抛 ConversionException
                continue
            elif any(tok in col_type for tok in ("INT", "DOUBLE", "FLOAT", "DECIMAL", "NUMERIC", "REAL")):
                # 数值型 epoch 解析仅限时间列，严禁把 volume=1000000000 误当 2001 年秒级 epoch！
                if not is_tcol:
                    continue
                is_float_col = any(tok in col_type for tok in ("DOUBLE", "FLOAT", "REAL"))
                finite_cond = (
                    f"({qcol} IS NOT NULL AND NOT isnan({qcol}) AND NOT isinf({qcol}))"
                    if is_float_col
                    else f"({qcol} IS NOT NULL)"
                )
                q_sql = (
                    "SELECT "
                    f"COUNT({qcol}), "
                    f"MAX(CASE WHEN {finite_cond} AND CAST({qcol} AS DOUBLE) BETWEEN {_MIN_EPOCH_SEC} AND {_MAX_EPOCH_SEC} THEN CAST({qcol} AS DOUBLE) END), "
                    f"MAX(CASE WHEN {finite_cond} AND CAST({qcol} AS DOUBLE) BETWEEN {_MIN_EPOCH_SEC * 1e3} AND {_MAX_EPOCH_SEC * 1e3} THEN CAST({qcol} AS DOUBLE) END), "
                    f"MAX(CASE WHEN {finite_cond} AND CAST({qcol} AS DOUBLE) BETWEEN {_MIN_EPOCH_SEC * 1e6} AND {_MAX_EPOCH_SEC * 1e6} THEN CAST({qcol} AS DOUBLE) END), "
                    f"MAX(CASE WHEN {finite_cond} AND CAST({qcol} AS DOUBLE) BETWEEN {_MIN_EPOCH_SEC * 1e9} AND {_MAX_EPOCH_SEC * 1e9} THEN CAST({qcol} AS DOUBLE) END) "
                    "FROM read_parquet(?)"
                )
                res_row = conn.execute(q_sql, [str(path)]).fetchone()
                non_null_cnt = int(res_row[0] or 0) if res_row else 0
                unit_maxes = res_row[1:] if res_row else ()
                col_max_dt: date | None = None
                for cand in unit_maxes:
                    if cand is None or isinstance(cand, bool):
                        continue
                    dt_u = _parse_epoch_number_to_utc_date(float(cand), allow_seconds=True)
                    if dt_u is not None and (col_max_dt is None or dt_u > col_max_dt):
                        col_max_dt = dt_u
                if non_null_cnt > 0 and col_max_dt is None:
                    raise HoldoutAirGapError(
                        f"Parquet 时间数值列 {col_name!r} 包含非空值但均无法解析为有效 epoch，fail-closed 拒绝放行: {path}"
                    )
                if col_max_dt is not None and (max_dt is None or col_max_dt > max_dt):
                    max_dt = col_max_dt
            elif "CHAR" in col_type or "STRING" in col_type or "TEXT" in col_type:
                # 全量流式扫描所有非空去重字符串（绝不 LIMIT 5000 截断！）
                cur = conn.execute(
                    f"SELECT DISTINCT CAST({qcol} AS VARCHAR) FROM read_parquet(?) WHERE {qcol} IS NOT NULL",
                    [str(path)],
                )
                while True:
                    batch = cur.fetchmany(4096)
                    if not batch:
                        break
                    for (raw_s,) in batch:
                        s = str(raw_s or "").strip()
                        if not s:
                            continue
                        if is_tcol:
                            dt_t = _parse_text_date_to_utc_date(s, allow_compact=True)
                            if dt_t is None:
                                try:
                                    dt_t = _parse_epoch_number_to_utc_date(float(s), allow_seconds=True)
                                except ValueError:
                                    dt_t = None
                            if dt_t is None:
                                raise HoldoutAirGapError(
                                    f"Parquet 时间文本列 {col_name!r} 包含无法解析的日期/时间值 {s!r}，fail-closed 拒绝放行: {path}"
                                )
                            if max_dt is None or dt_t > max_dt:
                                max_dt = dt_t
                        else:
                            dt_txt = _parse_text_date_to_utc_date(s, allow_compact=False)
                            if dt_txt is not None and (max_dt is None or dt_txt > max_dt):
                                max_dt = dt_txt
            elif any(tok in col_type for tok in ("STRUCT", "LIST", "MAP", "JSON", "UNION")):
                cur = conn.execute(
                    f"SELECT CAST({qcol} AS VARCHAR) FROM read_parquet(?) WHERE {qcol} IS NOT NULL",
                    [str(path)],
                )
                while True:
                    batch = cur.fetchmany(2048)
                    if not batch:
                        break
                    for (raw_s,) in batch:
                        for token in re.findall(
                            r"\d{4}[-/.]\d{1,2}[-/.]\d{1,2}(?:[T\s]\d{1,2}:\d{2}(?::\d{2})?(?:[Zz]|[+-]\d{2}:?\d{2})?)?|\d{1,2}[-/.]\d{1,2}[-/.]\d{4}|\d{13,19}",
                            str(raw_s or ""),
                        ):
                            dt_sub = _parse_bar_timestamp_to_utc_date(token)
                            if dt_sub is not None and (max_dt is None or dt_sub > max_dt):
                                max_dt = dt_sub
    except HoldoutAirGapError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise HoldoutAirGapError(f"扫描 Parquet 文件日期上界失败（fail-closed）: {path} ({exc})") from exc
    finally:
        conn.close()

    if max_dt is None:
        raise HoldoutAirGapError(f"Parquet 文件中未发现任何可证明日期上界的日期或时间戳列，fail-closed 拒绝放行: {path}")
    return max_dt


def _scan_json_obj_dates(obj: Any, *, key_hint: str = "") -> date | None:
    """递归扫描 JSON 对象的键与值（时间键解析失败 fail-closed；epoch 秒级解析仅限时间键）。"""
    max_dt: date | None = None
    is_tkey = _is_time_like_column(key_hint)
    if isinstance(obj, Mapping):
        for k, v in obj.items():
            k_str = str(k)
            dt_k = _parse_text_date_to_utc_date(k_str, allow_compact=(len(k_str) == 8 and k_str.isdigit()))
            if dt_k is None:
                try:
                    dt_k = _parse_epoch_number_to_utc_date(float(k_str), allow_seconds=False)
                except ValueError:
                    dt_k = None
            if dt_k is not None and (max_dt is None or dt_k > max_dt):
                max_dt = dt_k
            sub = _scan_json_obj_dates(v, key_hint=k_str)
            if sub is not None and (max_dt is None or sub > max_dt):
                max_dt = sub
    elif isinstance(obj, list):
        for item in obj:
            sub = _scan_json_obj_dates(item, key_hint=key_hint)
            if sub is not None and (max_dt is None or sub > max_dt):
                max_dt = sub
    elif isinstance(obj, str):
        s = obj.strip()
        if not s:
            return None
        dt_txt = _parse_text_date_to_utc_date(s, allow_compact=is_tkey or (len(s) == 8 and s.isdigit()))
        if dt_txt is not None:
            return dt_txt
        try:
            num = float(s)
        except ValueError as err:
            if is_tkey:
                raise HoldoutAirGapError(
                    f"JSON 时间字段 {key_hint!r} 包含无法解析的日期/时间值 {obj!r}，fail-closed 拒绝放行"
                ) from err
            return None
        dt_num = _parse_epoch_number_to_utc_date(num, allow_seconds=is_tkey)
        if dt_num is None and is_tkey and num != 0.0:
            raise HoldoutAirGapError(f"JSON 时间字段 {key_hint!r} 包含无法解析的时间数值 {obj!r}，fail-closed 拒绝放行")
        return dt_num
    elif isinstance(obj, (int, float)) and not isinstance(obj, bool):
        fval = float(obj)
        dt_num = _parse_epoch_number_to_utc_date(fval, allow_seconds=is_tkey)
        if dt_num is None and is_tkey and fval != 0.0:
            raise HoldoutAirGapError(f"JSON 时间字段 {key_hint!r} 包含无法解析的时间数值 {obj!r}，fail-closed 拒绝放行")
        return dt_num
    return max_dt


def _scan_json_file_max_utc_date(path: Path) -> date:
    from quant_system.data.pit_guard import OutOfRange, reject_holdout

    try:
        reject_holdout(path)
    except OutOfRange as exc:
        raise HoldoutAirGapError(str(exc)) from exc

    max_dt: date | None = None
    try:
        if path.suffix.lower() == ".jsonl":
            with path.open("r", encoding="utf-8-sig", errors="ignore") as fh:
                for line in fh:
                    s = line.strip()
                    if not s:
                        continue
                    obj = json.loads(s)
                    dt = _scan_json_obj_dates(obj)
                    if dt is not None and (max_dt is None or dt > max_dt):
                        max_dt = dt
        else:
            obj = json.loads(path.read_text(encoding="utf-8-sig", errors="ignore"))
            max_dt = _scan_json_obj_dates(obj)
    except HoldoutAirGapError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise HoldoutAirGapError(f"解析 JSON 数据文件失败（fail-closed）: {path} ({exc})") from exc
    if max_dt is None:
        raise HoldoutAirGapError(f"JSON 数据文件中未解析到任何有效日期/时间戳，fail-closed 拒绝放行: {path}")
    return max_dt


def _resolve_existing_data_files(data_path: str | Path) -> list[Path]:
    """枚举路径对应的所有真实文件（目录枚举全部普通文件，绝不静默跳过未知后缀如 .tsv）。"""
    raw = str(data_path or "").strip()
    if not raw:
        return []
    if any(ch in raw for ch in ("*", "?", "[")):
        return sorted(Path(p).resolve() for p in glob_mod.glob(raw, recursive=True) if Path(p).is_file())
    p = Path(raw)
    if p.is_file():
        return [p.resolve()]
    if p.is_dir():
        return sorted(f.resolve() for f in p.rglob("*") if f.is_file())
    return []


def _compute_files_fingerprint(files: Sequence[Path]) -> str:
    from quant_system.data.pit_guard import _file_identity

    h = hashlib.sha256()
    for fp in sorted(files):
        ident = _file_identity(fp)
        h.update(f"{fp}|{ident}\n".encode("utf-8"))
    return h.hexdigest()[:24]


def _check_forbidden_markers(raw_or_path: str | Path, markers: Sequence[str]) -> None:
    raw = str(raw_or_path or "").strip()
    if not raw:
        return
    candidates = [raw]
    try:
        if not any(ch in raw for ch in ("*", "?", "[")):
            resolved = str(Path(raw).resolve())
            if resolved != raw:
                candidates.append(resolved)
    except OSError:
        pass
    for cand in candidates:
        low = cand.replace("\\", "/").lower()
        for marker in markers:
            m = str(marker or "").strip().lower()
            if m and m in low:
                raise HoldoutAirGapError(f"数据路径命中封存留出集标记 '{marker}': {cand}")


def scan_data_path_max_utc_date(
    data_path: str | Path,
    *,
    forbidden_markers: Sequence[str] = _DEFAULT_FORBIDDEN_MARKERS,
) -> tuple[date, str]:
    """扫描本地文件/目录/glob 的真实最大 UTC 日期与全量内容指纹；无法证明上界或命中封存标记一律抛 HoldoutAirGapError。"""
    raw = str(data_path or "").strip()
    all_markers = tuple(dict.fromkeys([*_DEFAULT_FORBIDDEN_MARKERS, *(str(m) for m in forbidden_markers if m)]))
    _check_forbidden_markers(raw, all_markers)

    files = _resolve_existing_data_files(raw)
    if not files:
        raise HoldoutAirGapError(f"data_path 未指向任何可验证的真实数据文件，fail-closed 拒绝放行: {raw!r}")

    max_dt: date | None = None
    for f in files:
        _check_forbidden_markers(f, all_markers)
        suf = f.suffix.lower()
        if suf == ".csv":
            dt = _scan_csv_max_utc_date(f)
        elif suf == ".parquet":
            dt = _scan_parquet_max_utc_date(f)
        elif suf in {".json", ".jsonl"}:
            dt = _scan_json_file_max_utc_date(f)
        else:
            raise HoldoutAirGapError(f"不支持的数据文件格式，无法证明日期上界（fail-closed）: {f}")
        if max_dt is None or dt > max_dt:
            max_dt = dt

    if max_dt is None:
        raise HoldoutAirGapError(f"无法从 data_path 证明真实日期上界: {raw!r}")
    return max_dt, _compute_files_fingerprint(files)


def verify_data_path_for_air_gap(
    data_path: str | Path,
    *,
    forbidden_markers: Sequence[str] = _DEFAULT_FORBIDDEN_MARKERS,
) -> VerifiedDataset:
    """扫描磁盘真实数据路径（CSV/Parquet/JSON/目录/glob）并签发不可伪造的受控只读 VerifiedDataset 句柄。"""
    t_dp = type(data_path)
    if t_dp is str:
        raw = data_path.strip()
    elif t_dp is Path or t_dp is type(Path(".")):
        raw = str(data_path).strip()
    else:
        raise HoldoutAirGapError("data_path 必须为原生 str 或 pathlib.Path，拒绝自定义对象")
    max_dt, fp = scan_data_path_max_utc_date(raw, forbidden_markers=forbidden_markers)
    resolved_files = tuple(_resolve_existing_data_files(raw))
    if not resolved_files:
        raise HoldoutAirGapError(f"data_path 未解析出有效文件集合: {raw!r}")
    return _issue_verified_evidence(
        source_kind="file",
        max_utc_date=max_dt,
        source_fingerprint=fp,
        data_path=raw,
        resolved_files=resolved_files,
    )


def open_verified_dataset(
    source: Path | str | Mapping[str, Sequence[Mapping[str, Any]]],
    *,
    forbidden_markers: Sequence[str] = _DEFAULT_FORBIDDEN_MARKERS,
) -> VerifiedDataset:
    """统一入口：将磁盘数据路径或内存行情面板验证并封装为不可伪造的 VerifiedDataset 句柄。"""
    if type(source) is dict:
        return verify_panel_for_air_gap(source)
    return verify_data_path_for_air_gap(source, forbidden_markers=forbidden_markers)  # type: ignore[arg-type]


class CircuitBreakers:
    """焊死四道防过拟合与防烧钱硬熔断 + 双轨气隙锁 + 跨进程单调持久化（fail-closed）。"""

    def __init__(
        self,
        policy: EDFSPolicy,
        ledger: TrialLedgerStore,
        *,
        state_path: Path | str | None = None,
    ) -> None:
        self.policy = policy
        self.ledger = ledger
        self.state_path = Path(state_path) if state_path is not None else Path(policy.state_path)
        self._state_lock_path = self.state_path.with_suffix(self.state_path.suffix + ".lock")
        self._lock = threading.RLock()
        self._tripped: bool = False
        self._trip_reason: str = ""
        self._consecutive_errors: int = 0
        self._frozen_families: set[str] = set()
        self._trigger_state: dict[str, Any] = {}
        self._reset_epoch: int = 0
        self._state_seq: int = 0
        self._state_corrupted: bool = False
        self._load_state()

    # ------------------------------------------------------------------
    # 状态持久化（fail-closed + 跨进程文件锁 state_seq 单调版本合并，防损坏绕过与陈旧实例覆盖）
    # ------------------------------------------------------------------
    @staticmethod
    def _parse_non_neg_int_field(raw: dict[str, Any], name: str, default: int = 0) -> int:
        if name not in raw:
            return default
        val = raw[name]
        if isinstance(val, bool) or not isinstance(val, int) or val < 0:
            raise ValueError(f"熔断状态字段 {name} 非法（必须为非负整数）: {val!r}")
        return val

    def _read_disk_state_unlocked(self) -> dict[str, Any] | None:
        if not self.state_path.exists():
            return None
        raw = json.loads(self.state_path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError(f"熔断状态文件根节点非 JSON 对象: {self.state_path}")
        if "tripped" in raw and not isinstance(raw["tripped"], bool):
            raise ValueError("熔断状态字段 tripped 类型非法")
        if "frozen_families" in raw and not isinstance(raw["frozen_families"], list):
            raise ValueError("熔断状态字段 frozen_families 类型非法")
        if "trigger_state" in raw and not isinstance(raw["trigger_state"], dict):
            raise ValueError("熔断状态字段 trigger_state 类型非法")
        # 严格校验非负整数，彻底封堵 reset_epoch=-1、consecutive_errors="oops"/True 绕过！
        self._parse_non_neg_int_field(raw, "reset_epoch", 0)
        self._parse_non_neg_int_field(raw, "consecutive_errors", 0)
        self._parse_non_neg_int_field(raw, "state_seq", 0)
        return raw

    def _apply_disk_state_locked(self, raw: dict[str, Any]) -> None:
        disk_epoch = self._parse_non_neg_int_field(raw, "reset_epoch", 0)
        disk_seq = self._parse_non_neg_int_field(raw, "state_seq", 0)
        disk_tripped = bool(raw.get("tripped", False))
        disk_reason = str(raw.get("trip_reason") or "")
        disk_errors = self._parse_non_neg_int_field(raw, "consecutive_errors", 0)
        disk_frozen = {str(x) for x in (raw.get("frozen_families") or []) if str(x).strip()}
        disk_trigger = dict(raw.get("trigger_state") or {}) if isinstance(raw.get("trigger_state"), dict) else {}

        # 只要磁盘 epoch 更高，或同 epoch 下磁盘 state_seq 严格更高，磁盘状态即权威（消除陈旧实例复活旧错/旧 tripped/旧 trigger_state）
        if (disk_epoch > self._reset_epoch) or (disk_epoch == self._reset_epoch and disk_seq > self._state_seq):
            self._reset_epoch = disk_epoch
            self._state_seq = disk_seq
            self._tripped = disk_tripped
            self._trip_reason = disk_reason
            self._consecutive_errors = disk_errors
            self._frozen_families = disk_frozen | self._frozen_families
            self._trigger_state = disk_trigger
            self._state_corrupted = False
        elif disk_epoch == self._reset_epoch and disk_seq == self._state_seq:
            if disk_tripped and not self._tripped:
                self._tripped = True
                self._trip_reason = disk_reason or self._trip_reason
            elif disk_tripped and not self._trip_reason:
                self._trip_reason = disk_reason
            self._consecutive_errors = max(self._consecutive_errors, disk_errors)
            self._frozen_families |= disk_frozen
            if disk_trigger and not self._trigger_state:
                self._trigger_state = disk_trigger

    def _sync_from_disk_locked(self) -> None:
        with reentrant_file_lock(self._state_lock_path):
            try:
                raw = self._read_disk_state_unlocked()
                if raw is not None:
                    self._apply_disk_state_locked(raw)
            except Exception as exc:  # noqa: BLE001
                self._tripped = True
                self._state_corrupted = True
                self._trip_reason = f"corrupt_breaker_state({type(exc).__name__}): {exc}"
                return

    def _load_state(self) -> None:
        with self._lock:
            self._sync_from_disk_locked()

    def _atomic_write_payload_unlocked(self, payload: dict[str, Any]) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        encoded = json.dumps(payload, ensure_ascii=False, indent=2)
        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=self.state_path.parent,
                prefix=f".{self.state_path.stem}-",
                suffix=".tmp",
                delete=False,
            ) as fh:
                tmp_path = Path(fh.name)
                fh.write(encoded)
                fh.flush()
                os.fsync(fh.fileno())
            # Windows 防外部杀软/短读句柄瞬时占用导致 replace 偶发失败（若真实只读权限错会快速重试后原样抛出）
            last_err: BaseException | None = None
            for attempt in range(4):
                try:
                    os.replace(tmp_path, self.state_path)
                    tmp_path = None
                    last_err = None
                    break
                except PermissionError as exc:
                    last_err = exc
                    if attempt < 3:
                        time.sleep(0.01 * (attempt + 1))
            if last_err is not None:
                raise last_err
        finally:
            if tmp_path is not None:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass

    def _build_payload(
        self,
        *,
        tripped: bool,
        trip_reason: str,
        consecutive_errors: int,
        frozen_families: set[str],
        trigger_state: dict[str, Any],
        reset_epoch: int,
        state_seq: int,
    ) -> dict[str, Any]:
        return {
            "tripped": bool(tripped),
            "trip_reason": str(trip_reason),
            "state": SchedulerState.TRIPPED.value if tripped else SchedulerState.SLEEPING.value,
            "consecutive_errors": int(consecutive_errors),
            "frozen_families": sorted(frozen_families),
            "trigger_state": dict(trigger_state),
            "reset_epoch": int(reset_epoch),
            "state_seq": int(state_seq),
            "updated_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }

    def persist_state(
        self,
        trigger_state: dict[str, Any] | None = None,
        *,
        _allow_clear_trip: bool = False,
        _reset_errors: bool = False,
        _trigger_only: bool = False,
    ) -> None:
        """在跨进程文件锁内执行事务式读-改-写原子持久化（写盘成功后再提交内存）；损坏或写盘失败必须抛错并 fail-closed。"""
        with self._lock, reentrant_file_lock(self._state_lock_path):
            disk: dict[str, Any] | None = None
            if not _allow_clear_trip:
                disk = self._load_disk_or_fail_closed_unlocked()

            cand_epoch = self._reset_epoch
            cand_seq = self._state_seq
            cand_tripped = self._tripped
            cand_reason = self._trip_reason
            cand_errors = self._consecutive_errors
            cand_frozen = set(self._frozen_families)
            cand_trigger = dict(trigger_state) if trigger_state is not None else dict(self._trigger_state)

            if disk is not None and not _allow_clear_trip:
                disk_epoch = self._parse_non_neg_int_field(disk, "reset_epoch", 0)
                disk_seq = self._parse_non_neg_int_field(disk, "state_seq", 0)
                disk_tripped = bool(disk.get("tripped", False))
                disk_reason = str(disk.get("trip_reason") or "")
                disk_errors = self._parse_non_neg_int_field(disk, "consecutive_errors", 0)
                disk_frozen = {str(x) for x in (disk.get("frozen_families") or []) if str(x).strip()}
                disk_trigger = dict(disk.get("trigger_state") or {}) if isinstance(disk.get("trigger_state"), dict) else {}

                disk_is_newer = (disk_epoch > cand_epoch) or (disk_epoch == cand_epoch and disk_seq > cand_seq)
                if _trigger_only:
                    # 仅更新 trigger_state：绝不用陈旧内存覆盖磁盘 tripped / errors / frozen_families
                    cand_epoch = max(cand_epoch, disk_epoch)
                    cand_seq = max(cand_seq, disk_seq) + 1
                    if disk_epoch >= self._reset_epoch:
                        cand_tripped = disk_tripped
                        cand_reason = disk_reason if disk_tripped else ""
                        cand_errors = disk_errors
                    cand_frozen |= disk_frozen
                elif disk_is_newer:
                    # 磁盘已发生更高 epoch（如人工 reset_breaker）或更高 state_seq：以磁盘为权威基准，绝不复活旧 TRIPPED/旧计数
                    cand_epoch = disk_epoch
                    cand_seq = disk_seq + 1
                    cand_tripped = disk_tripped
                    cand_reason = disk_reason
                    cand_errors = disk_errors
                    cand_frozen |= disk_frozen
                    if trigger_state is None:
                        cand_trigger = disk_trigger
                else:
                    cand_epoch = max(cand_epoch, disk_epoch)
                    cand_seq = max(cand_seq, disk_seq) + 1
                    cand_tripped = bool(disk_tripped or cand_tripped)
                    cand_reason = cand_reason if cand_tripped and self._tripped and cand_reason else disk_reason
                    if _reset_errors and not cand_tripped:
                        cand_errors = 0
                    else:
                        cand_errors = max(disk_errors, cand_errors)
                    cand_frozen |= disk_frozen
                    if trigger_state is None and disk_trigger:
                        cand_trigger = disk_trigger
            elif _allow_clear_trip:
                prev_epoch = self._reset_epoch
                prev_seq = self._state_seq
                if self.state_path.exists():
                    try:
                        prev = self._read_disk_state_unlocked()
                        if prev is not None:
                            prev_epoch = max(prev_epoch, self._parse_non_neg_int_field(prev, "reset_epoch", 0))
                            prev_seq = max(prev_seq, self._parse_non_neg_int_field(prev, "state_seq", 0))
                            prev_frozen = {str(x) for x in (prev.get("frozen_families") or []) if str(x).strip()}
                            cand_frozen |= prev_frozen
                            if trigger_state is None and isinstance(prev.get("trigger_state"), dict):
                                cand_trigger = dict(prev["trigger_state"])
                    except Exception:
                        pass
                cand_epoch = prev_epoch + 1
                cand_seq = prev_seq + 1
                cand_tripped = False
                cand_reason = ""
                cand_errors = 0
            else:
                cand_seq = cand_seq + 1

            payload = self._build_payload(
                tripped=cand_tripped,
                trip_reason=cand_reason,
                consecutive_errors=cand_errors,
                frozen_families=cand_frozen,
                trigger_state=cand_trigger,
                reset_epoch=cand_epoch,
                state_seq=cand_seq,
            )
            try:
                self._atomic_write_payload_unlocked(payload)
            except Exception as exc:  # noqa: BLE001
                # 写盘失败绝不提交 _allow_clear_trip 清除状态；普通写失败保持内存熔断并向外抛错
                if not _trigger_only and not _allow_clear_trip:
                    self._tripped = True
                    if not self._trip_reason:
                        self._trip_reason = f"breaker_state_persist_failed: {exc}"
                raise

            # 仅在原子落盘成功后提交内存状态（事务提交）
            self._reset_epoch = cand_epoch
            self._state_seq = cand_seq
            self._tripped = cand_tripped
            self._trip_reason = cand_reason
            self._consecutive_errors = cand_errors
            self._frozen_families = cand_frozen
            self._trigger_state = cand_trigger
            self._state_corrupted = False

    def persist_trigger_state(self, trigger_state: dict[str, Any]) -> None:
        """仅持久化事件队列冷却/防抖状态，绝不覆盖磁盘熔断标志与冻结家族。"""
        self.persist_state(trigger_state=trigger_state, _trigger_only=True)

    def get_saved_trigger_state(self) -> dict[str, Any]:
        with self._lock:
            self._sync_from_disk_locked()
            return dict(self._trigger_state)

    @property
    def is_tripped(self) -> bool:
        with self._lock:
            self._sync_from_disk_locked()
            return self._tripped

    @property
    def trip_reason(self) -> str:
        with self._lock:
            self._sync_from_disk_locked()
            return self._trip_reason

    @property
    def consecutive_errors(self) -> int:
        with self._lock:
            self._sync_from_disk_locked()
            return self._consecutive_errors

    def is_family_frozen(self, hypothesis_id: str) -> bool:
        hid = str(hypothesis_id or "").strip()
        with self._lock:
            self._sync_from_disk_locked()
            return (hid in self._frozen_families) or self.ledger.is_family_frozen(hid)

    def freeze_family(self, hypothesis_id: str) -> None:
        """在单次跨进程文件锁内原子冻结指定家族（先同步最新磁盘版本，绝不复活已 reset 的旧 TRIPPED）。"""
        hid = str(hypothesis_id or "").strip()
        if not hid:
            return
        with self._lock, reentrant_file_lock(self._state_lock_path):
            disk = self._load_disk_or_fail_closed_unlocked()
            if disk is not None:
                self._apply_disk_state_locked(disk)
            cand_frozen = set(self._frozen_families) | {hid}
            cand_seq = self._state_seq + 1
            payload = self._build_payload(
                tripped=self._tripped,
                trip_reason=self._trip_reason,
                consecutive_errors=self._consecutive_errors,
                frozen_families=cand_frozen,
                trigger_state=self._trigger_state,
                reset_epoch=self._reset_epoch,
                state_seq=cand_seq,
            )
            try:
                self._atomic_write_payload_unlocked(payload)
            except Exception as exc:  # noqa: BLE001
                self._tripped = True
                if not self._trip_reason:
                    self._trip_reason = f"breaker_state_persist_failed: {exc}"
                raise
            self._frozen_families = cand_frozen
            self._state_seq = cand_seq

    def trip(self, reason: str) -> None:
        """在单次跨进程文件锁内原子触发 TRIPPED 并落盘（写盘失败保持内存熔断并抛错）。"""
        with self._lock, reentrant_file_lock(self._state_lock_path):
            disk = self._load_disk_or_fail_closed_unlocked()
            if disk is not None:
                self._apply_disk_state_locked(disk)
            cand_reason = str(reason)
            cand_seq = self._state_seq + 1
            payload = self._build_payload(
                tripped=True,
                trip_reason=cand_reason,
                consecutive_errors=self._consecutive_errors,
                frozen_families=self._frozen_families,
                trigger_state=self._trigger_state,
                reset_epoch=self._reset_epoch,
                state_seq=cand_seq,
            )
            self._tripped = True
            self._trip_reason = cand_reason
            try:
                self._atomic_write_payload_unlocked(payload)
            except Exception:
                raise
            self._state_seq = cand_seq

    def reset_breaker(self, *, operator_note: str) -> None:
        """人工审计解锁：事务式先递增 epoch 原子写盘，写盘失败绝不污染内存 _tripped 或 _reset_epoch。"""
        note = str(operator_note or "").strip()
        if not note:
            raise ValueError("人工解除熔断必须填写非空 operator_note 审计备注")
        self.persist_state(_allow_clear_trip=True)

    def _load_disk_or_fail_closed_unlocked(self) -> dict[str, Any] | None:
        try:
            return self._read_disk_state_unlocked()
        except Exception as exc:  # noqa: BLE001
            self._tripped = True
            self._state_corrupted = True
            self._trip_reason = f"corrupt_breaker_state({type(exc).__name__}): {exc}"
            raise CircuitBreakerTrippedError(self._trip_reason) from exc

    def record_success(self) -> None:
        """在同一把跨进程文件锁内原子读-改-写清零错误计数并递增 state_seq；若已 TRIPPED 绝不覆盖。"""
        with self._lock, reentrant_file_lock(self._state_lock_path):
            disk = self._load_disk_or_fail_closed_unlocked()
            if disk is not None:
                self._apply_disk_state_locked(disk)
            if self._tripped:
                return
            if self._consecutive_errors != 0:
                cand_seq = self._state_seq + 1
                payload = self._build_payload(
                    tripped=False,
                    trip_reason="",
                    consecutive_errors=0,
                    frozen_families=self._frozen_families,
                    trigger_state=self._trigger_state,
                    reset_epoch=self._reset_epoch,
                    state_seq=cand_seq,
                )
                try:
                    self._atomic_write_payload_unlocked(payload)
                except Exception as exc:  # noqa: BLE001
                    self._tripped = True
                    if not self._trip_reason:
                        self._trip_reason = f"breaker_state_persist_failed: {exc}"
                    raise
                self._consecutive_errors = 0
                self._state_seq = cand_seq

    def record_error(self, detail: str = "") -> None:
        """在单次跨进程文件锁临界区内原子完成 读权威磁盘版本 -> 单调+1 -> 判阈值 -> 原子落盘（杜绝跨实例丢更新与陈旧覆写）。"""
        with self._lock, reentrant_file_lock(self._state_lock_path):
            disk = self._load_disk_or_fail_closed_unlocked()
            if disk is not None:
                self._apply_disk_state_locked(disk)

            new_errors = self._consecutive_errors + 1
            new_tripped = self._tripped
            new_reason = self._trip_reason
            threshold = self.policy.breakers.max_consecutive_errors
            if new_errors >= threshold:
                new_tripped = True
                if not self._tripped or not new_reason:
                    new_reason = f"consecutive_errors({new_errors}): {detail}"
            new_seq = self._state_seq + 1

            payload = self._build_payload(
                tripped=new_tripped,
                trip_reason=new_reason,
                consecutive_errors=new_errors,
                frozen_families=self._frozen_families,
                trigger_state=self._trigger_state,
                reset_epoch=self._reset_epoch,
                state_seq=new_seq,
            )
            try:
                self._atomic_write_payload_unlocked(payload)
            except Exception as exc:  # noqa: BLE001
                self._tripped = True
                if not self._trip_reason:
                    self._trip_reason = f"breaker_state_persist_failed: {exc}"
                raise

            self._consecutive_errors = new_errors
            self._tripped = new_tripped
            self._trip_reason = new_reason
            self._state_seq = new_seq
            self._state_corrupted = False

            if new_errors >= threshold:
                raise CircuitBreakerTrippedError(self._trip_reason)

    # ------------------------------------------------------------------
    # 四道硬熔断 + 双轨气隙锁 + 语义指纹与全祖先链防换皮
    # ------------------------------------------------------------------
    def check_holdout_air_gap(
        self,
        task: HypothesisTask,
        *,
        now_utc: datetime | None = None,
        actual_max_date: date | str | None = None,
        data_evidence: VerifiedDataset | None = None,
        require_verified_data: bool = False,
    ) -> VerifiedDataset | None:
        """双轨物理气隙锁并返回唯一绑定的 VerifiedDataset 句柄；严禁 data_path 为空或与 evidence 不一致。"""
        # 零魔术方法前置校验：拒绝 HypothesisTask 子类及任何非原生字段在父进程触发 __str__/__eq__/__reduce__
        validate_hypothesis_task_strict(task, allow_none_params=True)
        if actual_max_date is not None and type(actual_max_date) not in (str, date, datetime):
            raise HoldoutAirGapError("非法 actual_max_date 类型（仅允许原生 str/date/datetime）")
        cb = self.policy.breakers
        if cb.holdout_accessible_by_scheduler:
            raise HoldoutAirGapError("策略配置异常：自动调度器绝不允许访问留出集")

        all_markers = tuple(
            dict.fromkeys([*_DEFAULT_FORBIDDEN_MARKERS, *(str(m) for m in cb.forbidden_holdout_path_markers if m)])
        )
        raw_path = task.data_path.strip()
        if raw_path:
            _check_forbidden_markers(raw_path, all_markers)

        end_dt = _parse_strict_iso_or_utc_date(task.data_end_date, field_name="data_end_date")

        if task.air_gap_mode == AirGapMode.ARCHIVE:
            seal_dt = date.fromisoformat(cb.holdout_seal_after_date)
            if end_dt >= seal_dt:
                raise HoldoutAirGapError(
                    f"Archive 气隙锁拦截：data_end_date={end_dt.isoformat()} >= 封存线 {seal_dt.isoformat()}"
                )
            ceiling = min(end_dt, seal_dt - timedelta(days=1))
        else:
            server_today = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc).date()
            if task.reference_now_date:
                ref_today = _parse_strict_iso_or_utc_date(task.reference_now_date, field_name="reference_now_date")
                if ref_today > server_today:
                    raise HoldoutAirGapError(
                        f"Rolling 气隙锁拦截：非法未来 reference_now_date={ref_today.isoformat()} > 服务器 UTC 当日 {server_today.isoformat()}"
                    )
            else:
                ref_today = server_today
            rolling_cutoff = ref_today - timedelta(days=cb.rolling_holdout_days)
            if end_dt > rolling_cutoff:
                raise HoldoutAirGapError(
                    f"Rolling 尾部气隙锁拦截：data_end_date={end_dt.isoformat()} 侵入近 {cb.rolling_holdout_days} 天封存窗 (安全线 <= {rolling_cutoff.isoformat()})"
                )
            ceiling = min(end_dt, rolling_cutoff)

        # 不可信自报 actual_data_max_date / 显式参数仅做单向拒绝（绝不作为已验证证明放行！）
        for obs_raw in (actual_max_date, task.actual_data_max_date):
            if obs_raw is not None:
                obs_dt = _parse_bar_timestamp_to_utc_date(obs_raw)
                if obs_dt is None:
                    raise HoldoutAirGapError(f"非法 actual_data_max_date: {obs_raw!r}")
                if obs_dt > end_dt:
                    raise HoldoutAirGapError(
                        f"数据真实最大日期 {obs_dt.isoformat()} 超过声明的 data_end_date={end_dt.isoformat()}，疑似伪造元数据绕过气隙锁"
                    )
                if obs_dt > ceiling:
                    raise HoldoutAirGapError(
                        f"数据真实最大日期 {obs_dt.isoformat()} 越过气隙安全上限 {ceiling.isoformat()}"
                    )

        bound_dataset: VerifiedDataset | None = None

        # 1) 若提供受信任 VerifiedDataset，强制校验签名、task.data_path 一致性、防 TOCTOU 篡改与日期上界
        if data_evidence is not None:
            ev = _assert_valid_evidence(data_evidence)
            if ev.source_kind == "file":
                if not raw_path:
                    raise HoldoutAirGapError(
                        "文件型 VerifiedDataset 要求 task.data_path 非空且与 evidence 严格一致，拒绝空 data_path"
                    )
                task_files = tuple(_resolve_existing_data_files(raw_path))
                if not task_files:
                    raise HoldoutAirGapError(
                        f"task.data_path 指向不存在或无法本地验证的路径，拒绝放行: {raw_path!r}"
                    )
                if task_files != ev.resolved_files:
                    raise HoldoutAirGapError(
                        f"task.data_path ({raw_path!r}) 与 VerifiedDataset 授权文件集合不一致，拒绝放行"
                    )
                ev_max_dt = ev.verify_integrity(forbidden_markers=all_markers)
                if ev_max_dt > end_dt:
                    raise HoldoutAirGapError(
                        f"可信数据证明最大日期 {ev_max_dt.isoformat()} 超过声明 data_end_date={end_dt.isoformat()}"
                    )
                if ev_max_dt > ceiling:
                    raise HoldoutAirGapError(
                        f"可信数据证明最大日期 {ev_max_dt.isoformat()} 越过气隙安全上限 {ceiling.isoformat()}"
                    )
                bound_dataset = ev
            elif ev.source_kind == "panel":
                if raw_path:
                    raise HoldoutAirGapError(
                        f"面板型 VerifiedDataset 不允许与非空磁盘 data_path ({raw_path!r}) 混用，拒绝不一致绑定"
                    )
                ev_max_dt = ev.verify_integrity(forbidden_markers=all_markers)
                if ev_max_dt > end_dt:
                    raise HoldoutAirGapError(
                        f"可信面板最大日期 {ev_max_dt.isoformat()} 超过声明 data_end_date={end_dt.isoformat()}"
                    )
                if ev_max_dt > ceiling:
                    raise HoldoutAirGapError(
                        f"可信面板最大日期 {ev_max_dt.isoformat()} 越过气隙安全上限 {ceiling.isoformat()}"
                    )
                bound_dataset = ev
            else:
                raise HoldoutAirGapError(f"不支持的 VerifiedDataset 类型: {ev.source_kind!r}")
        elif raw_path:
            # 2) 未传入预签发 VerifiedDataset 时，若 task.data_path 指向本地真实路径则实时全量扫描并签发绑定句柄
            existing_files = _resolve_existing_data_files(raw_path)
            p_raw = Path(raw_path)
            if existing_files or p_raw.exists():
                scanned_ds = verify_data_path_for_air_gap(raw_path, forbidden_markers=all_markers)
                if scanned_ds.max_utc_date > end_dt:
                    raise HoldoutAirGapError(
                        f"data_path 实测最大日期 {scanned_ds.max_utc_date.isoformat()} 超过声明 data_end_date={end_dt.isoformat()}"
                    )
                if scanned_ds.max_utc_date > ceiling:
                    raise HoldoutAirGapError(
                        f"data_path 实测最大日期 {scanned_ds.max_utc_date.isoformat()} 越过气隙安全上限 {ceiling.isoformat()}"
                    )
                bound_dataset = scanned_ds
            elif require_verified_data:
                raise HoldoutAirGapError(
                    f"data_path 指向不存在或无法本地验证的路径，拒绝放行: {raw_path!r}"
                )

        # 3) 执行阶段强制要求必须具备已绑定 VerifiedDataset 句柄
        if require_verified_data and bound_dataset is None:
            raise HoldoutAirGapError(
                "缺少可信实数据 VerifiedDataset 句柄（data_path 为空/不存在且未提供经 verify_panel_for_air_gap 或 "
                "verify_data_path_for_air_gap 签发的句柄），fail-closed 拒绝进入评估器"
            )
        return bound_dataset

    def _resolve_lineage_with_families(self, task: HypothesisTask) -> tuple[str, int, str, set[str]]:
        """无条件防换皮谱系归并：校验非负深度 + 全单元子指纹反查 + 全祖先链推导，返回 (eff_hid, eff_depth, fp, related_families)。"""
        validate_hypothesis_task_strict(task, allow_none_params=True)
        raw_depth = task.mutation_depth
        if type(raw_depth) is not int or raw_depth < 0:
            raise CircuitBreakerTrippedError(f"非法 mutation_depth: {raw_depth!r}（必须为非负整数）")

        unit_fps = extract_canonical_unit_fingerprints(task.strategy_code)
        fp = unit_fps[0] if unit_fps else canonical_code_fingerprint(task.strategy_code)
        eff_hid = task.hypothesis_id
        eff_depth = int(raw_depth)
        related_families: set[str] = {task.hypothesis_id} if task.hypothesis_id else set()

        # 1) 无论自报深度为何，对主指纹及全部独立顶层函数子指纹反查历史谱系（彻底封堵 def decoy(a): return a+1）
        fp_matched = False
        for cand_fp in unit_fps:
            if hasattr(self.ledger, "resolve_lineage_families_by_fingerprint"):
                hit3 = self.ledger.resolve_lineage_families_by_fingerprint(cand_fp)
                if hit3 is not None:
                    orig_fam, prev_max_depth, hit_fams = hit3
                    related_families |= hit_fams
                    if not fp_matched:
                        eff_hid = orig_fam
                        fp_matched = True
                    eff_depth = max(eff_depth, int(prev_max_depth) + 1)
            else:
                fp_hit = self.ledger.resolve_lineage_by_fingerprint(cand_fp)
                if fp_hit is not None:
                    orig_fam, prev_max_depth = fp_hit
                    related_families.add(orig_fam)
                    if not fp_matched:
                        eff_hid = orig_fam
                        fp_matched = True
                    eff_depth = max(eff_depth, int(prev_max_depth) + 1)

        # 2) 若提供了 parent_trial_id，沿完整祖先链推导深度并收集链上全部中间节点与根节点家族（防中间冻结被跳过或被 fp_hit 遮蔽）
        if task.parent_trial_id:
            if hasattr(self.ledger, "resolve_lineage_ancestry_families"):
                related_families |= set(self.ledger.resolve_lineage_ancestry_families(task.parent_trial_id))
            if hasattr(self.ledger, "resolve_lineage_by_parent"):
                parent_hit = self.ledger.resolve_lineage_by_parent(task.parent_trial_id)
                if parent_hit is not None:
                    parent_fam, derived_depth = parent_hit
                    related_families.add(parent_fam)
                    if not fp_matched:
                        eff_hid = parent_fam
                    eff_depth = max(eff_depth, int(derived_depth))

        if eff_hid:
            related_families.add(eff_hid)
        return eff_hid, eff_depth, fp, related_families

    def resolve_effective_lineage(self, task: HypothesisTask) -> tuple[str, int, str]:
        """无条件防换皮谱系归并：校验非负深度 + 指纹/子指纹反查 + parent_trial_id 父链深度推导。"""
        eff_hid, eff_depth, fp, _ = self._resolve_lineage_with_families(task)
        return eff_hid, eff_depth, fp

    def check_pre_execution_with_dataset(
        self,
        task: HypothesisTask,
        *,
        now_utc: datetime | None = None,
        actual_max_date: date | str | None = None,
        data_evidence: VerifiedDataset | None = None,
        require_verified_data: bool = False,
        reserve_quota: bool = False,
    ) -> tuple[str, int, str, VerifiedDataset | None]:
        """执行前一次性完成全部熔断、实数据气隙绑定、防重放、带有效权重的 trial intent 持久化与全谱系冻结校验。"""
        validate_hypothesis_task_strict(task, allow_none_params=True)
        with self._lock:
            self._sync_from_disk_locked()
            if self._tripped:
                raise CircuitBreakerTrippedError(f"调度器处于熔断锁死状态 (TRIPPED): {self._trip_reason}")

        # 1) 气隙锁最高优先（哪怕后续熔断也必须第一时间拒绝留出集访问，并绑定唯一 VerifiedDataset）
        bound_dataset = self.check_holdout_air_gap(
            task,
            now_utc=now_utc,
            actual_max_date=actual_max_date,
            data_evidence=data_evidence,
            require_verified_data=require_verified_data,
        )

        # 1.5) R3: 严禁空白 trial_id，严禁重放已入账或并发活跃预占的 trial_id（必须在任何 freeze_family 副作用之前检查！）
        tid = str(task.trial_id or "").strip()
        if not tid:
            raise ValueError("HypothesisTask.trial_id 不能为空")
        if reserve_quota:
            if not (hasattr(self.ledger, "has_trial_id") and hasattr(self.ledger, "acquire_execution_slot")):
                raise CircuitBreakerTrippedError("账本实现缺失原子唯一性与配额预占契约，fail-closed 拒绝执行")
        if hasattr(self.ledger, "has_trial_id") and self.ledger.has_trial_id(tid):
            raise DuplicateTrialIdError(f"trial_id 已存在于账本记录，禁止重放执行: {tid}")
        if hasattr(self.ledger, "has_active_reservation") and self.ledger.has_active_reservation(tid):
            raise DuplicateTrialIdError(f"trial_id 已存在活跃并发执行预占，禁止重复执行: {tid}")

        # 2) 防换皮谱系归并 + 全关联家族冻结锁（覆盖 eff_hid、自报家族、所有子指纹命中家族及完整父链祖先节点）
        eff_hid, eff_depth, fp, related_families = self._resolve_lineage_with_families(task)
        for fam in sorted(related_families):
            if self.is_family_frozen(fam):
                raise CircuitBreakerTrippedError(f"假设家族 '{fam}' 已被永久冻结 (FROZEN)，禁止继续变异探索")
        if eff_depth > self.policy.breakers.max_mutation_depth:
            self.freeze_family(eff_hid)
            raise CircuitBreakerTrippedError(
                f"变异深度超限 ({eff_depth} > {self.policy.breakers.max_mutation_depth})，家族 '{eff_hid}' 已永久 FROZEN"
            )

        # 3 & 4) 每日 L1+ 试验上限与每日 Token 硬预算熔断（跨进程原子预占 + 持久化带 effective_n_weight 的 trial intent）
        today = _utc_today_str(now_utc)
        if reserve_quota:
            acc = self.policy.accounting
            intent_weight = compute_effective_n_weight(
                max_stage_reached=FunnelStage.L1_FAST_SCREEN,
                status=TrialStatus.KILLED_L1,
                mutation_depth=eff_depth,
                weight_l0_killed=acc.weight_l0_killed,
                weight_l1_plus=acc.weight_l1_plus,
                adaptive_mutation_penalty=acc.adaptive_mutation_penalty,
            )
            try:
                ok, reason = self.ledger.acquire_execution_slot(
                    tid,
                    today,
                    max_daily_l1=self.policy.breakers.max_daily_l1_trials,
                    max_daily_tokens=self.policy.breakers.max_daily_tokens,
                    effective_n_weight=intent_weight,
                    hypothesis_id=eff_hid,
                    mutation_depth=eff_depth,
                )
            except TypeError:
                ok, reason = self.ledger.acquire_execution_slot(
                    tid,
                    today,
                    max_daily_l1=self.policy.breakers.max_daily_l1_trials,
                    max_daily_tokens=self.policy.breakers.max_daily_tokens,
                )
            if not ok:
                self.trip(reason)
                raise CircuitBreakerTrippedError(self._trip_reason)
        else:
            daily_l1 = self.ledger.get_daily_l1_count(today)
            if daily_l1 >= self.policy.breakers.max_daily_l1_trials:
                self.trip(f"daily_l1_cap_reached({daily_l1}/{self.policy.breakers.max_daily_l1_trials})")
                raise CircuitBreakerTrippedError(self._trip_reason)

            daily_tok = self.ledger.get_daily_token_cost(today)
            if daily_tok >= self.policy.breakers.max_daily_tokens:
                self.trip(f"daily_token_cap_reached({daily_tok}/{self.policy.breakers.max_daily_tokens})")
                raise CircuitBreakerTrippedError(self._trip_reason)

        return eff_hid, eff_depth, fp, bound_dataset

    def check_pre_execution(
        self,
        task: HypothesisTask,
        *,
        now_utc: datetime | None = None,
        actual_max_date: date | str | None = None,
        data_evidence: VerifiedDataset | None = None,
        require_verified_data: bool = False,
        reserve_quota: bool = False,
    ) -> tuple[str, int, str]:
        """执行前一次性完成全部熔断、实数据气隙、防重放与全谱系冻结校验（保持 3 元组签名兼容）。"""
        eff_hid, eff_depth, fp, _ = self.check_pre_execution_with_dataset(
            task,
            now_utc=now_utc,
            actual_max_date=actual_max_date,
            data_evidence=data_evidence,
            require_verified_data=require_verified_data,
            reserve_quota=reserve_quota,
        )
        return eff_hid, eff_depth, fp

    def remaining_token_budget(self, *, now_utc: datetime | None = None, exclude_trial_id: str = "") -> int:
        today = _utc_today_str(now_utc)
        used = self.ledger.get_daily_token_cost(today)
        reserved = (
            self.ledger.get_daily_reserved_tokens(today, exclude_trial_id=exclude_trial_id)
            if hasattr(self.ledger, "get_daily_reserved_tokens")
            else 0
        )
        return max(0, self.policy.breakers.max_daily_tokens - used - reserved)
