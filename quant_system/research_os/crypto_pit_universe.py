"""加密永续合约时点(PIT)币池归档、已下架合约回填与合约面值连续性复权引擎（Phase 1 · G2/G6）。"""

from __future__ import annotations

import csv
import io
import json
import urllib.request
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from quant_system.paths import CRYPTO_PIT_SNAPSHOTS_PATH

HttpGetBytesFn = Callable[[str, float], bytes]

# G6: 永续合约常见计价单位倍数映射（如 1000PEPEUSDT 表示 1 张合约名义等于 1000 枚底层现货）
CRYPTO_CONTRACT_MULTIPLIER_TABLE: dict[str, dict[str, Any]] = {
    "1000PEPEUSDT": {"underlying": "PEPE", "multiplier": 1000.0, "effective_utc": "2023-05-05T00:00:00+00:00"},
    "1000SHIBUSDT": {"underlying": "SHIB", "multiplier": 1000.0, "effective_utc": "2021-05-10T00:00:00+00:00"},
    "1000FLOKIUSDT": {"underlying": "FLOKI", "multiplier": 1000.0, "effective_utc": "2023-05-06T00:00:00+00:00"},
    "1000BONKUSDT": {"underlying": "BONK", "multiplier": 1000.0, "effective_utc": "2023-11-22T00:00:00+00:00"},
    "1000LUNCUSDT": {"underlying": "LUNC", "multiplier": 1000.0, "effective_utc": "2022-09-09T00:00:00+00:00"},
    "1000SATSUSDT": {"underlying": "SATS", "multiplier": 1000.0, "effective_utc": "2023-12-12T00:00:00+00:00"},
    "1000RATSUSDT": {"underlying": "RATS", "multiplier": 1000.0, "effective_utc": "2023-12-15T00:00:00+00:00"},
    "1000XECUSDT": {"underlying": "XEC", "multiplier": 1000.0, "effective_utc": "2023-07-04T00:00:00+00:00"},
    "1000CHEEMSUSDT": {"underlying": "CHEEMS", "multiplier": 1000.0, "effective_utc": "2024-11-25T00:00:00+00:00"},
    "1000CATUSDT": {"underlying": "CAT", "multiplier": 1000.0, "effective_utc": "2024-10-21T00:00:00+00:00"},
}

# G2: 已实测 data.binance.vision 留存完整历史归档的代表性下架永续合约注册表（用于防幸存者偏差基准测试）
CRYPTO_DELISTED_ARCHIVE_REGISTRY: dict[str, dict[str, str]] = {
    "LUNAUSDT": {"onboard_utc": "2021-02-09T00:00:00+00:00", "delist_utc": "2022-05-13T09:00:00+00:00", "reason": "UST_DEPEG_DELIST"},
    "FTTUSDT": {"onboard_utc": "2021-08-26T00:00:00+00:00", "delist_utc": "2022-11-14T09:00:00+00:00", "reason": "FTX_COLLAPSE_DELIST"},
    "SRMUSDT": {"onboard_utc": "2020-08-27T00:00:00+00:00", "delist_utc": "2022-11-28T09:00:00+00:00", "reason": "ECOSYSTEM_DELIST"},
    "RAYUSDT": {"onboard_utc": "2021-08-19T00:00:00+00:00", "delist_utc": "2022-11-28T09:00:00+00:00", "reason": "LIQUIDITY_DELIST"},
    "OMGUSDT": {"onboard_utc": "2020-07-10T00:00:00+00:00", "delist_utc": "2024-06-17T09:00:00+00:00", "reason": "EXCHANGE_DELIST"},
    "WAVESUSDT": {"onboard_utc": "2020-08-18T00:00:00+00:00", "delist_utc": "2024-06-17T09:00:00+00:00", "reason": "EXCHANGE_DELIST"},
    "ANTUSDT": {"onboard_utc": "2022-01-13T00:00:00+00:00", "delist_utc": "2024-02-20T09:00:00+00:00", "reason": "TOKEN_MIGRATION_DELIST"},
}


def _http_get_bytes(url: str, timeout: float = 8.0) -> bytes:
    from quant_system.venues.base import open_url_live

    req = urllib.request.Request(url, headers={"User-Agent": "PrismQuant-CryptoPIT/1.0"})
    with open_url_live(req, timeout=timeout) as resp:
        return resp.read(20 * 1024 * 1024)


def _to_epoch_sec(raw: Any) -> int:
    if isinstance(raw, (int, float)):
        v = int(raw)
        return v // 1000 if v > 10_000_000_000 else v
    text = str(raw or "").strip()
    if not text:
        return 0
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return int(dt.timestamp())
    except ValueError:
        return 0


def get_contract_multiplier(symbol: str) -> float:
    """查询永续合约计价单位倍数（1000PEPEUSDT -> 1000.0；常规合约 -> 1.0）。"""
    sym = str(symbol or "").strip().upper()
    entry = CRYPTO_CONTRACT_MULTIPLIER_TABLE.get(sym)
    if entry:
        return float(entry["multiplier"])
    if sym.startswith("1000000"):
        return 1_000_000.0
    if sym.startswith("1000"):
        return 1000.0
    return 1.0


def adjust_bars_for_contract_splits(
    bars: Sequence[Mapping[str, Any]],
    *,
    symbol: str,
    split_events: Sequence[Mapping[str, Any]] | None = None,
    normalize_to_unit_spot: bool = False,
) -> list[dict[str, Any]]:
    """按合约拆合事件或计价单位倍数对 K 线做严格守恒复权（名义成交额 c * v 保持不变）。"""
    sym = str(symbol or "").strip().upper()
    events_sorted: list[tuple[int, float]] = []
    for ev in split_events or []:
        ev_ts = _to_epoch_sec(ev.get("effective_ts") or ev.get("effective_utc"))
        ratio = float(ev.get("price_ratio") or ev.get("ratio") or 1.0)
        if ev_ts > 0 and ratio > 0.0 and abs(ratio - 1.0) > 1e-9:
            events_sorted.append((ev_ts, ratio))
    events_sorted.sort(key=lambda x: x[0])

    unit_div = get_contract_multiplier(sym) if normalize_to_unit_spot else 1.0
    out: list[dict[str, Any]] = []
    for b in bars:
        row = dict(b)
        t = int(row.get("t") or 0)
        # 历史向后复权：对早于拆合生效时间的 bar 乘以累积 price_ratio，成交量同步除以 price_ratio
        cum_ratio = 1.0
        for ev_ts, ratio in events_sorted:
            if t < ev_ts:
                cum_ratio *= ratio
        px_scale = cum_ratio / unit_div
        vol_scale = unit_div / cum_ratio
        for pk in ("o", "h", "l", "c"):
            if pk in row and row[pk] is not None:
                row[pk] = round(float(row[pk]) * px_scale, 10)
        if "v" in row and row["v"] is not None:
            row["v"] = round(float(row["v"]) * vol_scale, 6)
        row["contract_multiplier"] = get_contract_multiplier(sym)
        row["split_adjusted"] = bool(events_sorted or normalize_to_unit_spot)
        out.append(row)
    return out


def snapshot_exchange_contracts(
    *,
    venue: str = "binance",
    raw_exchange_info: Mapping[str, Any] | None = None,
    funding_intervals_map: Mapping[str, int] | None = None,
    http_get_bytes: HttpGetBytesFn | None = None,
    snapshot_path: Path | None = CRYPTO_PIT_SNAPSHOTS_PATH,
    persist: bool = True,
    now: datetime | None = None,
) -> dict[str, Any]:
    """抓取并追加写入当日交易所永续合约列表时点快照（仅追加 JSONL，绝不覆盖历史快照）。"""
    ref_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    snap_date = ref_now.strftime("%Y-%m-%d")
    getter = http_get_bytes or _http_get_bytes

    payload = raw_exchange_info
    if payload is None:
        raw = getter("https://fapi.binance.com/fapi/v1/exchangeInfo", 8.0)
        payload = json.loads(raw.decode("utf-8"))

    symbols_raw = list((payload or {}).get("symbols") or [])
    records: list[dict[str, Any]] = []
    for item in symbols_raw:
        if not isinstance(item, Mapping):
            continue
        sym = str(item.get("symbol") or "").strip().upper()
        if not sym or not sym.endswith("USDT"):
            continue
        ctype = str(item.get("contractType") or "PERPETUAL").upper()
        if ctype not in {"PERPETUAL", ""}:
            continue
        onboard_s = _to_epoch_sec(item.get("onboardDate"))
        delivery_s = _to_epoch_sec(item.get("deliveryDate"))
        # Binance 永续合约未下架时 deliveryDate 常为 4133404800000 (2100-12-25)
        delist_s = delivery_s if (0 < delivery_s < 3_800_000_000) else None
        status = str(item.get("status") or "TRADING").upper()
        if status != "TRADING" and delist_s is None:
            delist_s = int(ref_now.timestamp())
        iv_sec = int((funding_intervals_map or {}).get(sym) or item.get("fundingIntervalHours", 8) * 3600)
        if iv_sec not in {3600, 7200, 14400, 28800}:
            iv_sec = 28_800
        records.append({
            "snapshot_date_utc": snap_date,
            "snapshot_utc": ref_now.isoformat(timespec="seconds"),
            "venue": str(venue),
            "symbol": sym,
            "status": status,
            "onboard_ts": onboard_s,
            "delist_ts": delist_s,
            "funding_interval_sec": iv_sec,
            "contract_multiplier": get_contract_multiplier(sym),
        })

    if persist and snapshot_path is not None and records:
        p = Path(snapshot_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a", encoding="utf-8") as fh:
            for rec in records:
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")

    return {
        "ok": True,
        "snapshot_date_utc": snap_date,
        "venue": str(venue),
        "contracts_count": len(records),
        "trading_count": sum(1 for r in records if r["status"] == "TRADING"),
        "delisted_or_inactive_count": sum(1 for r in records if r["status"] != "TRADING"),
        "records": records,
    }


def load_pit_contract_snapshots(snapshot_path: Path | None = CRYPTO_PIT_SNAPSHOTS_PATH) -> list[dict[str, Any]]:
    """读取只追加 JSONL 时点合约快照。"""
    p = Path(snapshot_path or CRYPTO_PIT_SNAPSHOTS_PATH)
    if not p.is_file():
        return []
    rows: list[dict[str, Any]] = []
    for line in p.read_text(encoding="utf-8").splitlines():
        txt = line.strip()
        if not txt:
            continue
        try:
            obj = json.loads(txt)
            if isinstance(obj, dict) and obj.get("symbol"):
                rows.append(obj)
        except json.JSONDecodeError:
            continue
    return rows


def build_pit_active_windows(
    snapshots: Sequence[Mapping[str, Any]] | None = None,
    *,
    include_delisted_registry: bool = True,
) -> dict[str, tuple[int, int | None]]:
    """合并时点快照与已下架归档注册表，输出 {symbol: (onboard_ts, delist_ts_or_None)} 供回测 PIT 掩码使用。"""
    windows: dict[str, tuple[int, int | None]] = {}
    if include_delisted_registry:
        for sym, meta in CRYPTO_DELISTED_ARCHIVE_REGISTRY.items():
            windows[sym] = (_to_epoch_sec(meta.get("onboard_utc")), _to_epoch_sec(meta.get("delist_utc")) or None)

    for rec in snapshots or []:
        sym = str(rec.get("symbol") or "").strip().upper()
        if not sym:
            continue
        ob = _to_epoch_sec(rec.get("onboard_ts") or rec.get("onboard_utc"))
        dl_raw = rec.get("delist_ts") if rec.get("delist_ts") is not None else rec.get("delist_utc")
        dl = _to_epoch_sec(dl_raw) if dl_raw else None
        prev = windows.get(sym)
        if prev is None:
            windows[sym] = (ob, dl)
        else:
            merged_ob = min(prev[0], ob) if (prev[0] > 0 and ob > 0) else max(prev[0], ob)
            if prev[1] is not None and dl is not None:
                merged_dl: int | None = min(prev[1], dl)
            else:
                merged_dl = dl if dl is not None else prev[1]
            windows[sym] = (merged_ob, merged_dl)
    return windows


def get_pit_crypto_universe(
    as_of_utc: datetime | str,
    snapshots: Sequence[Mapping[str, Any]] | None = None,
    *,
    min_days_listed: int = 7,
    include_delisted_registry: bool = True,
) -> list[str]:
    """返回历史某一时点严格可见（已上线满 min_days_listed 天且尚未下架）的永续合约列表。"""
    as_of_ts = int(as_of_utc.timestamp()) if isinstance(as_of_utc, datetime) else _to_epoch_sec(as_of_utc)
    windows = build_pit_active_windows(snapshots, include_delisted_registry=include_delisted_registry)
    min_age_sec = max(0, int(min_days_listed)) * 86_400
    eligible: list[str] = []
    for sym, (ob_ts, dl_ts) in sorted(windows.items()):
        if ob_ts > 0 and (as_of_ts - ob_ts) < min_age_sec:
            continue
        if dl_ts is not None and as_of_ts > dl_ts:
            continue
        eligible.append(sym)
    return eligible


def parse_binance_vision_klines_zip(raw_zip_bytes: bytes) -> list[dict[str, Any]]:
    """解析 data.binance.vision USD-M 永续月度 K 线 ZIP（兼容含表头与无表头 CSV）。"""
    out: list[dict[str, Any]] = []
    with zipfile.ZipFile(io.BytesIO(raw_zip_bytes)) as zf:
        csv_names = [n for n in zf.namelist() if n.lower().endswith(".csv")]
        for name in csv_names:
            with zf.open(name) as fh:
                reader = csv.reader(io.TextIOWrapper(fh, encoding="utf-8", errors="ignore"))
                for row in reader:
                    if not row or len(row) < 6:
                        continue
                    try:
                        open_ms = int(float(row[0]))
                        o, h, l, c, v = float(row[1]), float(row[2]), float(row[3]), float(row[4]), float(row[5])
                    except ValueError:
                        continue
                    t = open_ms // 1000 if open_ms > 10_000_000_000 else open_ms
                    if t > 0 and c > 0:
                        qv = float(row[7]) if len(row) > 7 and row[7] else (v * c)
                        out.append({"t": t, "o": o, "h": h, "l": l, "c": c, "v": v, "qv": qv})
    out.sort(key=lambda x: int(x["t"]))
    return out


def parse_binance_vision_funding_zip(raw_zip_bytes: bytes) -> list[tuple[int, float]]:
    """解析 data.binance.vision USD-M 永续月度资金费率 ZIP。"""
    pts: dict[int, float] = {}
    with zipfile.ZipFile(io.BytesIO(raw_zip_bytes)) as zf:
        csv_names = [n for n in zf.namelist() if n.lower().endswith(".csv")]
        for name in csv_names:
            with zf.open(name) as fh:
                reader = csv.reader(io.TextIOWrapper(fh, encoding="utf-8", errors="ignore"))
                for row in reader:
                    if not row or len(row) < 3:
                        continue
                    try:
                        calc_ms = int(float(row[0]))
                        fr = float(row[2])
                    except ValueError:
                        continue
                    t = calc_ms // 1000 if calc_ms > 10_000_000_000 else calc_ms
                    if t > 0:
                        pts[t] = fr
    return sorted(pts.items(), key=lambda x: x[0])


def backfill_delisted_contract_klines(
    symbol: str,
    year_months: Sequence[str],
    *,
    interval: str = "1h",
    include_funding: bool = True,
    http_get_bytes: HttpGetBytesFn | None = None,
) -> dict[str, Any]:
    """从 data.binance.vision 归档源回填已下架永续合约的真实历史 K 线与资金费率。"""
    sym = str(symbol or "").strip().upper()
    getter = http_get_bytes or _http_get_bytes
    bars_by_t: dict[int, dict[str, Any]] = {}
    funding_pts: list[tuple[int, float]] = []
    errors: list[str] = []

    for ym in year_months:
        ym_clean = str(ym or "").strip()
        if not ym_clean:
            continue
        k_url = f"https://data.binance.vision/data/futures/um/monthly/klines/{sym}/{interval}/{sym}-{interval}-{ym_clean}.zip"
        try:
            k_bytes = getter(k_url, 10.0)
            for b in parse_binance_vision_klines_zip(k_bytes):
                bars_by_t[int(b["t"])] = b
        except Exception as exc:  # noqa: BLE001
            errors.append(f"klines:{ym_clean}:{type(exc).__name__}")
        if include_funding:
            f_url = f"https://data.binance.vision/data/futures/um/monthly/fundingRate/{sym}/{sym}-fundingRate-{ym_clean}.zip"
            try:
                f_bytes = getter(f_url, 10.0)
                funding_pts.extend(parse_binance_vision_funding_zip(f_bytes))
            except Exception as exc:  # noqa: BLE001
                errors.append(f"funding:{ym_clean}:{type(exc).__name__}")

    bars = [bars_by_t[k] for k in sorted(bars_by_t.keys())]
    funding_pts = sorted(dict(funding_pts).items(), key=lambda x: x[0])
    from quant_system.research_os.data_warehouse import infer_funding_interval_sec

    inferred_iv = infer_funding_interval_sec(funding_pts)
    fi = 0
    cur_fr = 0.0
    for b in bars:
        t = int(b["t"])
        while fi < len(funding_pts) and funding_pts[fi][0] <= t:
            cur_fr = funding_pts[fi][1]
            fi += 1
        b["funding_rate"] = cur_fr
        b["funding_interval_sec"] = inferred_iv
        b["derivs_source"] = "binance_vision_archive"

    return {
        "ok": len(bars) > 0,
        "symbol": sym,
        "interval": interval,
        "bars_count": len(bars),
        "funding_points_count": len(funding_pts),
        "funding_interval_sec": inferred_iv,
        "bars": bars,
        "errors": errors,
    }
