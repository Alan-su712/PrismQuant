"""H19 四柱学术因子月度选股观察清单生成器单元测试（纯离线 mock）。"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from quant_system.data.bars import Bar
from quant_system.strategy.h19_watchlist import (
    format_h19_watchlist_summary,
    generate_h19_watchlist_live,
)


def _mock_bars(sym: str, n: int, drift: float, vol_noise: float, volume: float) -> list[Bar]:
    # Build n weekdays ending on 2026-11-20 (before now = 2026-11-22)
    days = []
    cur = datetime(2026, 11, 20, 21, 0, tzinfo=timezone.utc)
    while len(days) < n:
        if cur.weekday() < 5:
            days.append(cur)
        cur -= timedelta(days=1)
    days.reverse()
    px = 100.0
    out: list[Bar] = []
    for idx, dt in enumerate(days):
        ret = drift + (vol_noise if idx % 2 == 0 else -vol_noise)
        px *= 1.0 + ret
        out.append(Bar(sym, dt, px * 0.995, px * 1.01, px * 0.99, px, volume))
    return out


def _mock_sec_facts(assets: float, cfo: float, ni: float, rev_now: float, rev_prev: float, oi: float) -> dict:
    # Minimal US-GAAP companyfacts structure matching SEC EDGAR schema
    def _q_rows(vals, end_dates, filed_dates):
        rows = []
        for v, ed, fd in zip(vals, end_dates, filed_dates):
            y, m, d = [int(x) for x in ed.split("-")]
            st = (datetime(y, m, d) - timedelta(days=89)).strftime("%Y-%m-%d")
            rows.append({"start": st, "end": ed, "val": v, "filed": fd, "form": "10-Q"})
        return rows

    ends = ["2024-09-30", "2024-12-31", "2025-03-31", "2025-06-30", "2025-09-30", "2025-12-31", "2026-03-31", "2026-06-30"]
    filed = ["2024-11-01", "2025-02-01", "2025-05-01", "2025-08-01", "2025-11-01", "2026-02-01", "2026-05-01", "2026-08-01"]
    rev_vals = [rev_prev / 4.0] * 4 + [rev_now / 4.0] * 4
    ni_vals = [ni / 5.0] * 4 + [ni / 4.0] * 4
    oi_vals = [oi / 4.0] * 8
    cfo_vals = [cfo / 4.0] * 8

    return {
        "facts": {
            "us-gaap": {
                "Assets": {"units": {"USD": [{"end": "2026-06-30", "val": assets, "filed": "2026-08-01", "form": "10-Q"}]}},
                "NetCashProvidedByUsedInOperatingActivities": {"units": {"USD": _q_rows(cfo_vals, ends, filed)}},
                "NetIncomeLoss": {"units": {"USD": _q_rows(ni_vals, ends, filed)}},
                "OperatingIncomeLoss": {"units": {"USD": _q_rows(oi_vals, ends, filed)}},
                "Revenues": {"units": {"USD": _q_rows(rev_vals, ends, filed)}},
            }
        }
    }


def test_live_h19_watchlist_ranks_quality_lowvol_winner_first(tmp_path: Path):
    now = datetime(2026, 11, 22, 16, 0, tzinfo=timezone.utc)
    bars_map = {
        "SPY": _mock_bars("SPY", 280, 0.0004, 0.004, 5_000_000),
        "AAA": _mock_bars("AAA", 280, 0.0014, 0.003, 2_000_000),  # strong smooth trend + low vol
        "BBB": _mock_bars("BBB", 280, 0.0002, 0.012, 1_500_000),  # mediocre trend + high vol
        "CCC": _mock_bars("CCC", 280, -0.0006, 0.018, 1_000_000),  # weak + volatile
    }
    facts_map = {
        "AAA": _mock_sec_facts(assets=100e9, cfo=30e9, ni=25e9, rev_now=80e9, rev_prev=60e9, oi=30e9),
        "BBB": _mock_sec_facts(assets=100e9, cfo=10e9, ni=8e9, rev_now=52e9, rev_prev=50e9, oi=10e9),
        "CCC": _mock_sec_facts(assets=100e9, cfo=2e9, ni=1e9, rev_now=40e9, rev_prev=48e9, oi=2e9),
    }
    out_path = tmp_path / "h19_watchlist.json"
    rep = generate_h19_watchlist_live(
        symbols=["AAA", "BBB", "CCC"],
        top_k=2,
        min_dollar_volume=1_000_000.0,
        save_path=out_path,
        fetch_bars_fn=lambda sym, _s, _e: bars_map[sym],
        fetch_facts_fn=lambda sym: facts_map.get(sym),
        now=now,
    )
    assert out_path.is_file()
    saved = json.loads(out_path.read_text(encoding="utf-8"))
    assert saved["source"] == "live_schwab_sec"
    assert saved["n_eligible"] == 3
    assert saved["n_sec_matched"] == 3
    assert len(saved["holdings"]) == 2
    assert saved["holdings"][0]["symbol"] == "AAA"
    assert saved["universe_ranks"]["CCC"]["rank"] == 3
    summary = format_h19_watchlist_summary(saved, highlight_symbols=["CCC"])
    assert "AAA" in summary and "CCC" in summary


def test_symbol_names_cover_all_live_h19_core_and_key_etfs():
    from quant_system.strategy.h19_watchlist import LIVE_H19_SP500_CORE
    from quant_system.symbol_names import SYMBOL_NAMES_CN, cn_name

    missing = [s for s in (*LIVE_H19_SP500_CORE, "SPY", "QQQ", "SHY", "IWM", "SPCX") if not cn_name(s)]
    assert missing == [], f"缺少中文简称的标的：{missing}"
    assert SYMBOL_NAMES_CN["MU"] == "美光科技"
    assert SYMBOL_NAMES_CN["SPCX"] == "SpaceX"
