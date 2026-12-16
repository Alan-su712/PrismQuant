"""实时波动率期限结构与期权恐慌预警模块（CBOE VIX/VIX3M/VVIX + 嘉信 QQQ 期权曲面）。

严格只读、绝不抛异常阻断主交易循环：
- 优先使用盘中嘉信 QQQ 期权链实时 `term_ratio_30_90` 与 `skew_25d`（15 分钟缓存节流）；
- 日度读取 CBOE 官方免费公开 VIX / VIX3M / VVIX 历史与最新收盘序列（12 小时磁盘缓存 + 供因果 ML 特征对齐）；
- 期限结构急性倒挂 (`term_ratio >= 1.06`) 判定为 `BACKWARDATION`（恐慌倒挂），主动将新开仓单槽预算缩放至 `0.78` 倍；`term_ratio >= 1.00` 或 `VVIX >= 115` 或 `VIX >= 22` 标记为 `ELEVATED`（升温预警，`1.0` 倍不误伤 V 型反转）。
"""

from __future__ import annotations

import csv
import io
import json
import math
import time
import urllib.request
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path

from quant_system.calendar import ET, is_regular_session
from quant_system.io_utils import atomic_write_json, ensure_utc
from quant_system.paths import CBOE_LIVE_VOL_CACHE_PATH

CBOE_LIVE_URLS: dict[str, str] = {
    "vix": "https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv",
    "vix3m": "https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX3M_History.csv",
    "vvix": "https://cdn.cboe.com/api/global/us_indices/daily_prices/VVIX_History.csv",
}
_USER_AGENT = "AIQuant2/2.0 (local-research@aiquant.local)"


@dataclass(frozen=True)
class VolSignal:
    """波动率与期权期限结构风控快照。"""

    as_of: str
    vix: float | None
    vix3m: float | None
    vvix: float | None
    term_ratio: float | None
    qqq_opt_term_ratio: float | None
    qqq_skew_25d: float | None
    panic_level: str  # "CALM" | "ELEVATED" | "BACKWARDATION"
    size_multiplier: float
    source: str


def _clean_pos_float(val) -> float | None:
    if val is None:
        return None
    try:
        x = float(val)
    except (TypeError, ValueError):
        return None
    return x if (math.isfinite(x) and x > 0.0) else None


def _clean_float(val) -> float | None:
    if val is None:
        return None
    try:
        x = float(val)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def compute_vol_signal(
    vix: float | None,
    vix3m: float | None,
    vvix: float | None,
    qqq_opt_term_ratio: float | None = None,
    qqq_skew_25d: float | None = None,
    *,
    as_of: str = "",
    source: str = "live",
) -> VolSignal:
    """按波动率期限结构与 VVIX 计算恐慌等级及仓位缩放系数。"""
    vix_c = _clean_pos_float(vix)
    vix3m_c = _clean_pos_float(vix3m)
    vvix_c = _clean_pos_float(vvix)
    opt_tr = _clean_pos_float(qqq_opt_term_ratio)
    skew = _clean_float(qqq_skew_25d)

    vix_ratio = (vix_c / vix3m_c) if (vix_c is not None and vix3m_c is not None) else None
    eff_ratio = opt_tr if opt_tr is not None else vix_ratio

    is_high_skew = skew is not None and skew >= 0.08
    is_backwardation = eff_ratio is not None and eff_ratio >= 1.06
    is_elevated = (
        (eff_ratio is not None and eff_ratio >= 1.00)
        or (vvix_c is not None and vvix_c >= 115.0)
        or (vix_c is not None and vix_c >= 22.0)
        or is_high_skew
    )

    if is_backwardation:
        panic_level = "BACKWARDATION"
        size_mult = 0.68 if is_high_skew else 0.78
    elif is_elevated:
        panic_level = "ELEVATED"
        size_mult = 1.0
    else:
        panic_level = "CALM"
        size_mult = 1.0

    return VolSignal(
        as_of=str(as_of or ""),
        vix=round(vix_c, 2) if vix_c is not None else None,
        vix3m=round(vix3m_c, 2) if vix3m_c is not None else None,
        vvix=round(vvix_c, 2) if vvix_c is not None else None,
        term_ratio=round(eff_ratio, 4) if eff_ratio is not None else None,
        qqq_opt_term_ratio=round(opt_tr, 4) if opt_tr is not None else None,
        qqq_skew_25d=round(skew, 4) if skew is not None else None,
        panic_level=panic_level,
        size_multiplier=size_mult,
        source=source,
    )


def _parse_cboe_csv_series(text: str) -> dict[str, float]:
    reader = csv.reader(io.StringIO(text))
    header = next(reader, None)
    if not header:
        return {}
    cols = [c.strip().upper() for c in header]
    date_idx = cols.index("DATE") if "DATE" in cols else 0
    val_idx = cols.index("CLOSE") if "CLOSE" in cols else (len(cols) - 1)

    series: dict[str, float] = {}
    for row in reader:
        if len(row) <= max(date_idx, val_idx):
            continue
        raw_d = row[date_idx].strip()
        raw_v = row[val_idx].strip()
        if not raw_d or not raw_v:
            continue
        iso_d = ""
        for fmt in ("%m/%d/%Y", "%Y-%m-%d", "%m/%d/%y"):
            try:
                iso_d = datetime.strptime(raw_d, fmt).date().isoformat()
                break
            except ValueError:
                continue
        if not iso_d:
            continue
        val = _clean_pos_float(raw_v)
        if val is not None:
            series[iso_d] = val
    return series


def _atomic_write_json(path: Path, payload: dict) -> None:
    try:
        atomic_write_json(path, payload, indent=None)
    except OSError:
        pass


def _read_cboe_cache(path: Path) -> dict[str, dict[str, float]] | None:
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(raw, dict):
        return None
    out: dict[str, dict[str, float]] = {}
    for key in ("vix", "vix3m", "vvix"):
        sub = raw.get(key)
        if not isinstance(sub, dict):
            out[key] = {}
        else:
            out[key] = {str(d): float(v) for d, v in sub.items() if _clean_pos_float(v) is not None}
    return out


def fetch_cboe_vol_history(
    *,
    cache_path: Path = CBOE_LIVE_VOL_CACHE_PATH,
    max_age_hours: float = 12.0,
) -> dict[str, dict[str, float]]:
    """拉取并缓存 CBOE 官方免费公开 VIX / VIX3M / VVIX 日线序列（失败自动回退旧缓存）。"""
    if cache_path.is_file():
        try:
            age_s = time.time() - cache_path.stat().st_mtime
            if age_s <= max(0.0, float(max_age_hours)) * 3600.0:
                cached = _read_cboe_cache(cache_path)
                if cached and cached.get("vix"):
                    return cached
        except OSError:
            pass

    result: dict[str, dict[str, float]] = {"vix": {}, "vix3m": {}, "vvix": {}}
    any_ok = False
    from quant_system.venues.base import open_url_live

    for name, url in CBOE_LIVE_URLS.items():
        try:
            req = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})
            with open_url_live(req, timeout=12.0) as resp:
                text = resp.read().decode("utf-8", errors="replace")
            parsed = _parse_cboe_csv_series(text)
            if parsed:
                result[name] = parsed
                any_ok = True
        except Exception:  # noqa: BLE001
            continue

    if any_ok and result["vix"]:
        _atomic_write_json(cache_path, result)
        return result

    stale = _read_cboe_cache(cache_path)
    if stale is not None:
        return stale
    return result


def fetch_live_qqq_option_surface() -> tuple[float | None, float | None]:
    """只读读取嘉信盘中 QQQ 期权链 30D/90D 期限结构比与 25D 偏度（失败安全返回 None, None）。"""
    try:
        from quant_system.broker import schwab_oauth
        from quant_system.options.schwab_chain import parse_schwab_chain, summarize_surface
    except Exception:  # noqa: BLE001
        return None, None

    if not schwab_oauth.ready():
        return None, None

    for attempt in range(2):
        try:
            client = schwab_oauth.client()
            resp = client.get_option_chain("QQQ", strike_count=16)
            if int(getattr(resp, "status_code", 0)) != 200:
                return None, None
            df = parse_schwab_chain(resp.json())
            if df.empty:
                return None, None
            surf = summarize_surface(df)
            return _clean_pos_float(surf.term_ratio_30_90), _clean_float(surf.skew_25d)
        except Exception:  # noqa: BLE001
            if attempt == 0:
                schwab_oauth.reset_client()
                continue
            return None, None
    return None, None


class LiveVolMonitor:
    """组合 CBOE 日频波动率曲线 + 盘中 15 分钟节流嘉信 QQQ 期权曲面的实时风控监控器。"""

    def __init__(
        self,
        *,
        cache_path: Path = CBOE_LIVE_VOL_CACHE_PATH,
        allow_network: bool = True,
    ) -> None:
        self.cache_path = Path(cache_path)
        self.allow_network = bool(allow_network)
        self._cboe_day: str | None = None
        self._cboe_hist: dict[str, dict[str, float]] = {"vix": {}, "vix3m": {}, "vvix": {}}
        self._opt_fetched_at: datetime | None = None
        self._opt_term_ratio: float | None = None
        self._opt_skew_25d: float | None = None

    def _ensure_cboe(self, today_et: str, allow_network: bool) -> None:
        if self._cboe_day == today_et and self._cboe_hist.get("vix"):
            return
        self._cboe_day = today_et
        if allow_network:
            self._cboe_hist = fetch_cboe_vol_history(cache_path=self.cache_path)
        else:
            cached = _read_cboe_cache(self.cache_path)
            if cached is not None:
                self._cboe_hist = cached

    def vix_ratio_by_day(self, today_et: str | None = None, *, allow_network: bool | None = None) -> dict[str, float]:
        """返回 `{YYYY-MM-DD: VIX/VIX3M}` 历史映射，供因果 ML 在严格 <= 今日约束下对齐特征。"""
        net = self.allow_network if allow_network is None else bool(allow_network)
        day = today_et or datetime.now(ET).strftime("%Y-%m-%d")
        self._ensure_cboe(day, net)
        vix_m = self._cboe_hist.get("vix") or {}
        vix3m_m = self._cboe_hist.get("vix3m") or {}
        if not vix_m or not vix3m_m:
            return {}
        out: dict[str, float] = {}
        last_v3 = 17.0
        for d in sorted(vix_m):
            if d in vix3m_m and vix3m_m[d] > 0:
                last_v3 = vix3m_m[d]
            if last_v3 > 0:
                out[d] = round(float(vix_m[d] / last_v3), 4)
        return out

    def get_signal(self, now: datetime, *, allow_network: bool | None = None) -> VolSignal:
        net = self.allow_network if allow_network is None else bool(allow_network)
        ref = now if now.tzinfo else now.replace(tzinfo=timezone.utc)
        et_now = ref.astimezone(ET)
        today_et = et_now.strftime("%Y-%m-%d")

        try:
            self._ensure_cboe(today_et, net)
        except Exception:  # noqa: BLE001
            pass

        vix_m = self._cboe_hist.get("vix") or {}
        vix3m_m = self._cboe_hist.get("vix3m") or {}
        vvix_m = self._cboe_hist.get("vvix") or {}

        # 严格只取 <= today_et 的最新记录
        def _latest(m: dict[str, float]) -> tuple[str, float | None]:
            keys = [d for d in m if d <= today_et]
            if not keys:
                return "", None
            kd = max(keys)
            return kd, m[kd]

        d_v, vix_val = _latest(vix_m)
        _d3, vix3m_val = _latest(vix3m_m)
        _dvv, vvix_val = _latest(vvix_m)

        # 超过 30 分钟（1800s）自动过期清空盘中期权曲面缓存，防止跨时段/隔夜陈旧读数残留
        if (
            self._opt_fetched_at is not None
            and (ref - ensure_utc(self._opt_fetched_at)).total_seconds() > 1800.0
        ):
            self._opt_term_ratio = None
            self._opt_skew_25d = None

        # 盘中最多每 15 分钟刷新一次嘉信 QQQ 期权链曲面；刷新失败立即清空回退 CBOE
        if net and is_regular_session(ref):
            need_opt = (
                self._opt_fetched_at is None
                or (ref - ensure_utc(self._opt_fetched_at)).total_seconds() >= 900.0
            )
            if need_opt:
                self._opt_fetched_at = ref
                opt_tr, opt_sk = fetch_live_qqq_option_surface()
                if opt_tr is not None or opt_sk is not None:
                    self._opt_term_ratio = opt_tr
                    self._opt_skew_25d = opt_sk
                else:
                    self._opt_term_ratio = None
                    self._opt_skew_25d = None

        src_parts = []
        if vix_val is not None:
            src_parts.append("CBOE")
        if self._opt_term_ratio is not None:
            src_parts.append("QQQ期权")
        source = "+".join(src_parts) if src_parts else ("offline" if not net else "default")

        return compute_vol_signal(
            vix_val,
            vix3m_val,
            vvix_val,
            qqq_opt_term_ratio=self._opt_term_ratio,
            qqq_skew_25d=self._opt_skew_25d,
            as_of=d_v or today_et,
            source=source,
        )


def vol_signal_to_dict(sig: VolSignal) -> dict:
    """序列化 `VolSignal` 供 status.json 与看板使用。"""
    return asdict(sig)
