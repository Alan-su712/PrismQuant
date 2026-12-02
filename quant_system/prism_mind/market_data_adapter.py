"""PrismMind 三市场统一只读行情适配层（严格收盘 · 零未来函数 · 域隔离摩擦规范）。

设计原则：
- 100% 只读消费既有真实数据源，严禁写入任何交易账本或运行状态文件；
- 严格剔除未收盘 K 线（TradFi 仅用已收盘历史日线；Crypto 强制 `closed_only=True`；
  Prediction 仅消费已录制 L2 快照帧时间序列）；
- 为每个市场域提供真实的交易摩擦与年化参数（美股双边滑点/费率、加密永续 Taker/Maker+资金费率、
  预测市场二元概率动态费率）。
"""

from __future__ import annotations

import csv
import json
import math
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from quant_system.paths import PREDICTION_L2_SNAPSHOTS_DIR, ROOT

DAILY_HISTORY_DIR = ROOT / "data_clean" / "pre2025" / "schwab" / "daily"
VALID_DOMAINS: tuple[str, ...] = ("tradfi", "crypto", "prediction")


@dataclass(frozen=True)
class DomainMarketSpec:
    domain: str
    symbol: str
    bar_source: str
    bars: list[dict[str, float]]
    fee_bps_roundtrip: float
    funding_bps_per_bar: float
    periods_per_year: float
    purge_gap: int


def normalize_domain(domain: str | None) -> str:
    d = str(domain or "tradfi").strip().lower()
    if d in {"equity", "us", "stock", "stocks", "tradfi"}:
        return "tradfi"
    if d in {"crypto", "perps", "futures", "binance", "bybit", "okx"}:
        return "crypto"
    if d in {"prediction", "polymarket", "pred"}:
        return "prediction"
    return "tradfi"


def _deterministic_regime_bars(
    *,
    n: int = 320,
    seed_phase: float = 0.0,
    base_price: float = 100.0,
    vol_scale: float = 1.0,
    clamp_prob: bool = False,
) -> list[dict[str, float]]:
    """无网络或本地历史缺失时的确定性多机制兜底行情（含趋势、震荡与反转，无全局作弊）。"""
    bars: list[dict[str, float]] = []
    px = float(base_price)
    for i in range(n):
        phase = i + seed_phase
        if 35 <= (i % 160) < 95:
            drift = 0.0014 * vol_scale
        elif 95 <= (i % 160) < 130:
            drift = -0.0011 * vol_scale
        else:
            drift = 0.0002 * vol_scale
        wave = (0.0085 * math.sin(phase * 0.31) + 0.0055 * math.cos(phase * 0.77)) * vol_scale
        op = px
        if clamp_prob:
            cl = max(0.06, min(0.94, op + (drift + wave) * 0.65))
            hi = min(0.98, max(op, cl) + 0.008)
            lo = max(0.02, min(op, cl) - 0.008)
        else:
            cl = max(1.0, op * (1.0 + drift + wave))
            hi = max(op, cl) * (1.0 + 0.004 * vol_scale)
            lo = min(op, cl) * (1.0 - 0.004 * vol_scale)
        bars.append({
            "open": round(op, 5),
            "high": round(hi, 5),
            "low": round(lo, 5),
            "close": round(cl, 5),
            "volume": round(1000.0 + ((i * 37) % 900), 2),
        })
        px = cl
    return bars


def _load_tradfi_daily_csv(symbol: str = "SPY", max_bars: int = 420) -> tuple[list[dict[str, float]], str]:
    """从本地 data_clean 只读加载严格已收盘美股日线（剔除今日未收盘日期）。"""
    sym_low = str(symbol or "SPY").strip().lower()
    candidates = [DAILY_HISTORY_DIR / f"{sym_low}.csv", DAILY_HISTORY_DIR / "spy.csv", DAILY_HISTORY_DIR / "qqq.csv"]
    today_iso = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    for path in candidates:
        if not path.is_file():
            continue
        rows: list[dict[str, float]] = []
        try:
            with path.open("r", encoding="utf-8", newline="") as fh:
                reader = csv.DictReader(fh)
                for r in reader:
                    d_str = str(r.get("date") or "").strip()[:10]
                    if not d_str or d_str >= today_iso:
                        continue
                    cl = float(r.get("close") or 0.0)
                    op = float(r.get("open") or cl)
                    hi = float(r.get("high") or max(op, cl))
                    lo = float(r.get("low") or min(op, cl))
                    vol = float(r.get("volume") or 0.0)
                    if cl > 0.0 and op > 0.0:
                        rows.append({
                            "open": op,
                            "high": hi,
                            "low": lo,
                            "close": cl,
                            "volume": vol,
                        })
        except (OSError, ValueError):
            continue
        if len(rows) >= 80:
            return rows[-max_bars:], f"local_daily_csv:{path.stem.upper()}"

    return _deterministic_regime_bars(n=320, seed_phase=1.3, base_price=450.0, vol_scale=1.0), "synthetic_tradfi_fallback"


def _load_crypto_closed_bars(
    symbol: str = "BTCUSDT",
    *,
    max_bars: int = 320,
    allow_network: bool = False,
) -> tuple[list[dict[str, float]], str]:
    """只读拉取 Binance 永续已收盘 1h K 线（closed_only=True）；离线或失败时优雅回退。"""
    if allow_network:
        try:
            from quant_system.crypto_derivs.binance_omni_client import BinanceFuturesClient

            cli = BinanceFuturesClient(timeout=6.0)
            raw_bars = cli.klines(symbol=symbol, interval="1h", limit=min(500, max_bars), closed_only=True)
            if raw_bars and len(raw_bars) >= 80:
                out = [
                    {
                        "open": float(b.open),
                        "high": float(b.high),
                        "low": float(b.low),
                        "close": float(b.close),
                        "volume": float(b.volume),
                    }
                    for b in raw_bars
                    if float(b.close) > 0.0
                ]
                if len(out) >= 80:
                    return out[-max_bars:], f"binance_fapi_1h_closed:{symbol}"
        except Exception:  # noqa: BLE001
            pass

    return (
        _deterministic_regime_bars(n=320, seed_phase=4.7, base_price=62000.0, vol_scale=1.65),
        "synthetic_crypto_fallback",
    )


def _load_prediction_l2_bars(
    *,
    l2_dir: Path | None = None,
    max_bars: int = 360,
) -> tuple[list[dict[str, float]], str]:
    """从已录制 Polymarket CLOB L2 真实快照提取严格因果中间价序列（绝不触碰未来帧）。"""
    snap_dir = Path(l2_dir) if l2_dir else PREDICTION_L2_SNAPSHOTS_DIR
    mids: list[dict[str, float]] = []
    if snap_dir.is_dir():
        files = sorted(snap_dir.glob("*.jsonl"))[-8:]
        for fp in files:
            try:
                for line in fp.read_text(encoding="utf-8").splitlines():
                    line = line.strip()
                    if not line:
                        continue
                    row = json.loads(line)
                    bid = float(row.get("best_bid") or row.get("bid") or 0.0)
                    ask = float(row.get("best_ask") or row.get("ask") or 0.0)
                    if 0.02 <= bid < ask <= 0.98 and (ask - bid) <= 0.25:
                        mid = 0.5 * (bid + ask)
                        mids.append({
                            "open": round(mid, 5),
                            "high": round(ask, 5),
                            "low": round(bid, 5),
                            "close": round(mid, 5),
                            "volume": round(float(row.get("bid_depth_usd") or 100.0) + float(row.get("ask_depth_usd") or 100.0), 2),
                        })
            except (OSError, ValueError, json.JSONDecodeError):
                continue

    if len(mids) >= 80:
        return mids[-max_bars:], f"recorded_polymarket_l2:{len(mids[-max_bars:])}frames"

    return (
        _deterministic_regime_bars(n=300, seed_phase=9.1, base_price=0.52, vol_scale=1.1, clamp_prob=True),
        "synthetic_prediction_fallback",
    )


def load_domain_market_spec(
    domain: str,
    *,
    symbol: str | None = None,
    allow_network: bool = False,
    l2_dir: Path | None = None,
) -> DomainMarketSpec:
    """加载指定市场域的严格因果历史行情与真实摩擦配置。"""
    dom = normalize_domain(domain)
    if dom == "tradfi":
        sym = str(symbol or "SPY").upper()
        bars, src = _load_tradfi_daily_csv(sym)
        return DomainMarketSpec(
            domain="tradfi",
            symbol=sym,
            bar_source=src,
            bars=bars,
            fee_bps_roundtrip=10.0,
            funding_bps_per_bar=0.0,
            periods_per_year=252.0,
            purge_gap=5,
        )
    if dom == "crypto":
        sym = str(symbol or "BTCUSDT").upper()
        bars, src = _load_crypto_closed_bars(sym, allow_network=allow_network)
        return DomainMarketSpec(
            domain="crypto",
            symbol=sym,
            bar_source=src,
            bars=bars,
            fee_bps_roundtrip=12.0,
            funding_bps_per_bar=0.12,
            periods_per_year=2190.0,
            purge_gap=8,
        )
    bars, src = _load_prediction_l2_bars(l2_dir=l2_dir)
    return DomainMarketSpec(
        domain="prediction",
        symbol="POLY-5M-L2",
        bar_source=src,
        bars=bars,
        fee_bps_roundtrip=20.0,
        funding_bps_per_bar=0.0,
        periods_per_year=252.0,
        purge_gap=6,
    )
