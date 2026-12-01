"""SEC EDGAR 官方季度 Form 3/4/5 内部人公开市场交易（P/S）批量下载与严格点时（PIT）特征提取器。

严格防未来函数与数据封口边界：
- 仅使用公开披露日 `filing_date`（绝不使用 `trans_date`），确保信号严格在 SEC EDGAR 公开后才可见；
- 仅保留公开市场买入 `TRANS_CODE == 'P'` 与公开市场卖出 `TRANS_CODE == 'S'`（剔除期权行权/股权激励授予）；
- 写入 `data_clean/pre2025/sec_form4_open_market.parquet` 时严格截断 `filing_date <= 2024-12-31`，
  每次研究加载前均调用 `data_layer.guard.ensure_parquet_max` 强校验。
"""

from __future__ import annotations

import csv
import io
import math
import sys
import time
import urllib.request
import zipfile
from bisect import bisect_left, bisect_right
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from quant_system.altdata.sec_8k_reader import resolve_sec_user_agent, throttle_sec_request
from quant_system.backtest.pit_momentum_audit import SAMPLE_END
from quant_system.paths import ROOT

sys.path.insert(0, str(ROOT / "research"))

FORM4_PARQUET = ROOT / "data_clean" / "pre2025" / "sec_form4_open_market.parquet"
FORM4_SHARD_DIR = ROOT / ".runtime" / "tmp" / "form4_quarters"
SEC_BULK_URL = "https://www.sec.gov/files/structureddata/data/insider-transactions-data-sets/{year}q{q}_form345.zip"
USER_AGENT = resolve_sec_user_agent()
CSUITE_KEYWORDS = ("CEO", "CHIEF EXECUTIVE", "CFO", "CHIEF FINANCIAL", "PRESIDENT", "COO", "CHIEF OPERATING")


def _parse_sec_date(text: str) -> date | None:
    s = (text or "").strip().upper()
    if not s:
        return None
    for fmt in ("%d-%b-%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


def _is_csuite(title: str, rel: str) -> bool:
    t = (title or "").upper()
    if any(kw in t for kw in CSUITE_KEYWORDS):
        return True
    return False


def _parse_quarter_zip(raw_bytes: bytes, max_date: date = SAMPLE_END) -> pd.DataFrame:
    """从单个季度 Form 3/4/5 ZIP 内存中解析出公开市场买入/卖出记录（严格 filing_date <= max_date）。"""
    zf = zipfile.ZipFile(io.BytesIO(raw_bytes))

    # 1. SUBMISSION.tsv -> accession -> (filing_date, issuer_cik, symbol)
    sub_map: dict[str, tuple[date, str, str]] = {}
    with zf.open("SUBMISSION.tsv") as fh:
        reader = csv.DictReader(io.TextIOWrapper(fh, encoding="utf-8", errors="replace"), delimiter="\t")
        for row in reader:
            doc = (row.get("DOCUMENT_TYPE") or "").strip().upper()
            if not doc.startswith("4"):
                continue
            fdate = _parse_sec_date(row.get("FILING_DATE") or "")
            if fdate is None or fdate > max_date:
                continue
            cik_raw = (row.get("ISSUERCIK") or "").strip()
            if not cik_raw or not cik_raw.isdigit():
                continue
            acc = (row.get("ACCESSION_NUMBER") or "").strip()
            if not acc:
                continue
            sym = (row.get("ISSUERTRADINGSYMBOL") or "").strip().upper()[:16]
            sub_map[acc] = (fdate, cik_raw.zfill(10), sym)

    # 2. REPORTINGOWNER.tsv -> accession -> (owner_cik, is_csuite, is_officer_or_dir)
    owner_map: dict[str, tuple[str, bool]] = {}
    with zf.open("REPORTINGOWNER.tsv") as fh:
        reader = csv.DictReader(io.TextIOWrapper(fh, encoding="utf-8", errors="replace"), delimiter="\t")
        for row in reader:
            acc = (row.get("ACCESSION_NUMBER") or "").strip()
            if acc not in sub_map:
                continue
            ocik = (row.get("RPTOWNERCIK") or "").strip().zfill(10)
            csuite = _is_csuite(row.get("RPTOWNER_TITLE") or "", row.get("RPTOWNER_RELATIONSHIP") or "")
            prev = owner_map.get(acc)
            if prev is None:
                owner_map[acc] = (ocik, csuite)
            elif csuite and not prev[1]:
                owner_map[acc] = (prev[0], True)

    # 3. NONDERIV_TRANS.tsv -> filter strictly to TRANS_CODE in ('P', 'S') with positive shares & price
    records: list[tuple] = []
    with zf.open("NONDERIV_TRANS.tsv") as fh:
        reader = csv.DictReader(io.TextIOWrapper(fh, encoding="utf-8", errors="replace"), delimiter="\t")
        for row in reader:
            code = (row.get("TRANS_CODE") or "").strip().upper()
            if code not in ("P", "S"):
                continue
            acc = (row.get("ACCESSION_NUMBER") or "").strip()
            meta = sub_map.get(acc)
            if meta is None:
                continue
            try:
                shares = float(row.get("TRANS_SHARES") or 0.0)
                price = float(row.get("TRANS_PRICEPERSHARE") or 0.0)
            except ValueError:
                continue
            if not (math.isfinite(shares) and math.isfinite(price) and shares > 0 and 0.5 <= price <= 500_000.0):
                continue
            dollar = shares * price
            if dollar < 1_000.0 or dollar > 5_000_000_000.0:
                continue
            fdate, cik, sym = meta
            ocik, csuite = owner_map.get(acc, ("0000000000", False))
            records.append((fdate, cik, sym, code, ocik, bool(csuite), float(dollar)))

    return pd.DataFrame(
        records,
        columns=["filing_date", "issuer_cik", "symbol", "trans_code", "owner_cik", "is_csuite", "dollar_value"],
    )


def fetch_and_seal_form4_pre2025(
    start_year: int = 2009,
    start_quarter: int = 3,
    end_year: int = 2024,
    end_quarter: int = 4,
    output_path: Path = FORM4_PARQUET,
    shard_dir: Path = FORM4_SHARD_DIR,
    max_date: date = SAMPLE_END,
) -> Path:
    """分季度流式下载并清洗 SEC Form 3/4/5 公开市场交易，严格封死 <= 2024-12-31。"""
    shard_dir.mkdir(parents=True, exist_ok=True)
    quarters: list[tuple[int, int]] = []
    for y in range(start_year, end_year + 1):
        for q in range(1, 5):
            if (y, q) < (start_year, start_quarter) or (y, q) > (end_year, end_quarter):
                continue
            quarters.append((y, q))

    shard_paths: list[Path] = []
    for idx, (y, q) in enumerate(quarters, 1):
        sp = shard_dir / f"{y}q{q}.parquet"
        if sp.exists():
            shard_paths.append(sp)
            continue
        url = SEC_BULK_URL.format(year=y, q=q)
        last_err: Exception | None = None
        for attempt in range(3):
            try:
                from quant_system.venues.base import open_url_live

                throttle_sec_request()
                req = urllib.request.Request(url, headers={"User-Agent": resolve_sec_user_agent()})
                with open_url_live(req, timeout=45) as resp:
                    raw = resp.read()
                df_q = _parse_quarter_zip(raw, max_date=max_date)
                df_q.to_parquet(sp, index=False)
                shard_paths.append(sp)
                last_err = None
                break
            except Exception as err:  # noqa: BLE001
                last_err = err
                time.sleep(1.5 * (attempt + 1))
        if last_err is not None:
            print(f"[warn] Form4 {y}q{q} skipped after 3 attempts: {last_err}", flush=True)
        if idx % 8 == 0 or idx == len(quarters):
            print(f"[form4] progress {idx}/{len(quarters)} ({y}q{q})", flush=True)
        time.sleep(0.20)

    parts = [pd.read_parquet(p) for p in shard_paths if p.exists()]
    if not parts:
        raise RuntimeError("No SEC Form 4 quarter shards downloaded.")
    full = pd.concat(parts, ignore_index=True)
    full = full[full["filing_date"] <= max_date].sort_values(["issuer_cik", "filing_date"]).reset_index(drop=True)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    full.to_parquet(output_path, index=False)
    return output_path


class PitForm4Index:
    """按 CIK 预排序的严格点时 Form 4 索引（所有查询仅看 filing_date < as_of，零未来函数）。"""

    def __init__(self, df: pd.DataFrame) -> None:
        self._by_cik: dict[str, tuple[list[date], np.ndarray, list[str], np.ndarray, np.ndarray]] = {}
        if df.empty:
            return
        df = df.sort_values(["issuer_cik", "filing_date"])
        for cik, grp in df.groupby("issuer_cik", sort=False):
            ds = [d.date() if hasattr(d, "date") else d for d in grp["filing_date"]]
            is_buy = (grp["trans_code"].to_numpy() == "P")
            owners = grp["owner_cik"].astype(str).tolist()
            csuite = grp["is_csuite"].to_numpy(dtype=bool)
            dollars = grp["dollar_value"].to_numpy(dtype=float)
            self._by_cik[str(cik).zfill(10)] = (ds, is_buy, owners, csuite, dollars)

    @classmethod
    def load_pre2025(cls, path: Path = FORM4_PARQUET) -> PitForm4Index:
        from data_layer.guard import ensure_parquet_max

        ensure_parquet_max(path, "filing_date", SAMPLE_END)
        df = pd.read_parquet(path)
        return cls(df)

    def features_asof(
        self,
        cik: str | None,
        as_of: date,
        lookback_days: int = 90,
    ) -> tuple[int, float, float, float, bool]:
        """严格用 (as_of - lookback_days <= filing_date < as_of) 计算内部人特征。

        返回 (n_distinct_buyers, buy_dollar, sell_dollar, net_buy_ratio, has_csuite_buy)。
        """
        if not cik:
            return 0, 0.0, 0.0, 0.0, False
        entry = self._by_cik.get(str(cik).zfill(10))
        if entry is None:
            return 0, 0.0, 0.0, 0.0, False
        ds, is_buy, owners, csuite, dollars = entry
        win_start = as_of - timedelta(days=lookback_days)
        lo = bisect_left(ds, win_start)
        hi = bisect_left(ds, as_of)  # STRICTLY < as_of (zero same-day filing leakage)
        if lo >= hi:
            return 0, 0.0, 0.0, 0.0, False

        buyers: set[str] = set()
        buy_dol = 0.0
        sell_dol = 0.0
        csuite_buy = False
        for i in range(lo, hi):
            if is_buy[i]:
                buy_dol += float(dollars[i])
                buyers.add(owners[i])
                if csuite[i]:
                    csuite_buy = True
            else:
                sell_dol += float(dollars[i])
        tot = buy_dol + sell_dol
        net_ratio = (buy_dol - sell_dol) / tot if tot > 0 else 0.0
        return len(buyers), buy_dol, sell_dol, net_ratio, csuite_buy


if __name__ == "__main__":
    p = fetch_and_seal_form4_pre2025()
    df = pd.read_parquet(p)
    print(f"Saved {p}: {len(df):,} rows, filing_date {df['filing_date'].min()}..{df['filing_date'].max()}, "
          f"P={(df['trans_code'] == 'P').sum():,}, S={(df['trans_code'] == 'S').sum():,}, "
          f"CIKs={df['issuer_cik'].nunique():,}")
