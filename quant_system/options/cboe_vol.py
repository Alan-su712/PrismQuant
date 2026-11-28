"""CBOE 官方免费波动率指数（VIX / VIX3M / VVIX）下载与 pre2025 封口加载器。

严格边界：写入 data_clean/pre2025/cboe/cboe_vol_pre2025.parquet 时只保留 date <= 2024-12-31，
每次回测读取均调用 data_layer.guard.ensure_parquet_max 校验上限，绝不触碰 2025+ 数据。
"""

from __future__ import annotations

import io
import sys
import urllib.request
from datetime import date
from pathlib import Path

import pandas as pd

from quant_system.backtest.pit_momentum_audit import SAMPLE_END
from quant_system.paths import ROOT

sys.path.insert(0, str(ROOT / "research"))

CBOE_DIR = ROOT / "data_clean" / "pre2025" / "cboe"
CBOE_PARQUET = CBOE_DIR / "cboe_vol_pre2025.parquet"
CBOE_URLS: dict[str, str] = {
    "vix": "https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv",
    "vix3m": "https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX3M_History.csv",
    "vvix": "https://cdn.cboe.com/api/global/us_indices/daily_prices/VVIX_History.csv",
}
USER_AGENT = "AIQuantResearch/2.0 (local-research@aiquant.local)"


def _parse_cboe_csv(text: str, col_name: str, max_date: date = SAMPLE_END) -> pd.DataFrame:
    df = pd.read_csv(io.StringIO(text))
    df.columns = [str(c).strip().upper() for c in df.columns]
    date_col = "DATE" if "DATE" in df.columns else df.columns[0]
    val_col = "CLOSE" if "CLOSE" in df.columns else df.columns[-1]
    out = pd.DataFrame({
        "date": pd.to_datetime(df[date_col], errors="coerce").dt.date,
        col_name: pd.to_numeric(df[val_col], errors="coerce"),
    })
    out = out.dropna(subset=["date", col_name])
    out = out[(out["date"] <= max_date) & (out[col_name] > 0)]
    return out.drop_duplicates(subset=["date"], keep="last").sort_values("date")


def fetch_and_seal_cboe_pre2025(output_path: Path = CBOE_PARQUET, max_date: date = SAMPLE_END) -> Path:
    """从 CBOE 官方下载 VIX/VIX3M/VVIX，严格截断 <= 2024-12-31 后封口写入 Parquet。"""
    from quant_system.venues.base import open_url_live

    frames: list[pd.DataFrame] = []
    for name, url in CBOE_URLS.items():
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with open_url_live(req, timeout=20) as resp:
            text = resp.read().decode("utf-8", errors="replace")
        frames.append(_parse_cboe_csv(text, name, max_date=max_date))

    merged = frames[0]
    for f in frames[1:]:
        merged = merged.merge(f, on="date", how="outer")
    merged = merged.sort_values("date").reset_index(drop=True)
    merged = merged[merged["date"] <= max_date].copy()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    merged.to_parquet(output_path, index=False)
    return output_path


def load_cboe_vol_pre2025(path: Path = CBOE_PARQUET) -> pd.DataFrame:
    """加载已封口的 CBOE 波动率数据（<= 2024-12-31），强校验日期上限。"""
    from data_layer.guard import ensure_parquet_max

    if not path.exists():
        fetch_and_seal_cboe_pre2025(path)
    ensure_parquet_max(path, "date", SAMPLE_END)
    df = pd.read_parquet(path)
    df["date"] = pd.to_datetime(df["date"])
    return df.sort_values("date").set_index("date")
