"""阶段二回归测试：Deribit 障碍期权偏度跳跃去偏、1m 离散监控修正、近端插针护栏与欧式/美式分级风控。"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from quant_system.prediction.deribit_options_pricer import (
    BARRIER_SKEW_DIFFUSION_WEIGHT,
    POLYMARKET_BINANCE_1M_HOURS,
    TOUCH_BARRIER_EXTRA_MIN_EDGE_PCT,
    build_deribit_surface_from_rows,
    execute_deribit_surface_paper_entries,
    price_crypto_strike_from_surface,
    scan_deribit_crypto_strike_opportunities,
)
from quant_system.prediction.prediction_ledger import PredictionPaperLedger


def _make_skewed_btc_surface(now: datetime) -> dict[str, Any]:
    """构造含左尾恐慌偏度与近端平值波动率的 BTC 期权曲面（覆盖 1d / 14d）。"""
    rows: list[dict[str, Any]] = []
    spot = 45693.83
    for exp_tag, atm_iv, skew_put in [("19DEC26", 46.8, 62.0), ("01JAN27", 54.0, 82.0)]:
        for strike, iv, otype in [
            (38000, skew_put + 6.0, "P"),
            (40000, skew_put, "P"),
            (44000, atm_iv + 6.0, "P"),
            (45500, atm_iv, "P"),
            (46000, atm_iv, "C"),
            (48000, atm_iv + 2.0, "C"),
            (52000, atm_iv + 5.0, "C"),
        ]:
            rows.append(
                {
                    "instrument_name": f"BTC-{exp_tag}-{strike}-{otype}",
                    "mark_iv": iv,
                    "underlying_price": spot,
                    "index_price": spot,
                    "open_interest": 120.0,
                    "volume": 20.0,
                    "best_bid": 0.02,
                }
            )
    return build_deribit_surface_from_rows("BTC", rows, now=now)


def _make_skewed_eth_surface(now: datetime) -> dict[str, Any]:
    """构造复刻 ETH 现货 $1498、ATM=58%、$1200 Put=91.9% 的高左尾偏度曲面。"""
    rows: list[dict[str, Any]] = []
    spot = 1498.0
    for strike, iv, otype in [
        (1100, 99.0, "P"),
        (1200, 91.9, "P"),
        (1350, 72.0, "P"),
        (1500, 58.0, "C"),
        (1650, 59.0, "C"),
        (1800, 62.0, "C"),
    ]:
        rows.append(
            {
                "instrument_name": f"ETH-01JAN27-{strike}-{otype}",
                "mark_iv": iv,
                "underlying_price": spot,
                "index_price": spot,
                "open_interest": 150.0,
                "volume": 25.0,
                "best_bid": 0.02,
            }
        )
    return build_deribit_surface_from_rows("ETH", rows, now=now)


def _fake_book(mid_yes: float, spread: float = 0.01) -> dict[str, Any]:
    bb = max(0.02, round(mid_yes - spread * 0.5, 4))
    ba = min(0.98, round(mid_yes + spread * 0.5, 4))
    return {
        "best_bid": bb,
        "best_ask": ba,
        "bids": [{"price": bb, "size": 500.0}],
        "asks": [{"price": ba, "size": 500.0}],
    }


def _flat_kline_tx(_url: str, _params: dict[str, Any] | None = None) -> tuple[int, Any]:
    return 200, []


def test_touch_up_1m_monitoring_and_proximity_wick_guard_blocks_no() -> None:
    """复刻 Dec 18 BTC 差 0.67% 贴近 $46,000 触碰盘：1m 监控prob显著高于1h，且扫描器硬锁拦截 BET_NO。"""
    now = datetime(2026, 12, 18, 18, 11, 0, tzinfo=timezone.utc)
    surf = _make_skewed_btc_surface(now)

    p_1m = price_crypto_strike_from_surface(
        surface=surf,
        strike_usd=46000.0,
        payoff_type="TOUCH_UP",
        target_t_yr=0.45 / 365.0,
        vrp_ratio=0.99,
        monitoring_interval_hours=POLYMARKET_BINANCE_1M_HOURS,
    )
    p_1h = price_crypto_strike_from_surface(
        surface=surf,
        strike_usd=46000.0,
        payoff_type="TOUCH_UP",
        target_t_yr=0.45 / 365.0,
        vrp_ratio=0.99,
        monitoring_interval_hours=1.0,
    )
    assert p_1m is not None and p_1h is not None
    # 1m 监控相比旧 1h 监控应大幅消除 BGK 过松下调，更贴近真实插针概率
    assert p_1m["prob_yes"] > p_1h["prob_yes"] + 0.05

    # 默认 monitoring_interval_hours 即 1m 监控
    p_def = price_crypto_strike_from_surface(
        surface=surf,
        strike_usd=46000.0,
        payoff_type="TOUCH_UP",
        target_t_yr=0.45 / 365.0,
        vrp_ratio=0.99,
    )
    assert p_def is not None and p_def["prob_yes"] == p_1m["prob_yes"]

    # 扫描器场景：市场报 YES=0.73 / NO=0.27（故意诱使逆势买 NO），近端护栏必须拦截并 PASS
    end_dt = (now + timedelta(hours=10.8)).isoformat(timespec="seconds")
    raw_mk = [
        {
            "id": "m_btc_46k_dec18",
            "question": "Will Bitcoin reach $46,000 on December 18?",
            "endDate": end_dt,
            "outcomePrices": json.dumps(["0.73", "0.27"]),
            "clobTokenIds": json.dumps(["tok_y", "tok_n"]),
            "liquidityNum": 50000.0,
            "feesEnabled": True,
        }
    ]
    scan = scan_deribit_crypto_strike_opportunities(
        bankroll_usd=1000.0,
        min_edge_pct=4.0,
        fetch_clob_depth=True,
        surfaces_override={"BTC": surf},
        raw_markets_override=raw_mk,
        clob_books_override={"tok_y": _fake_book(0.73), "tok_n": _fake_book(0.27)},
        kline_transport=_flat_kline_tx,
        persist=False,
        now=now,
    )
    assert scan["matched_count"] == 1
    row = scan["rows"][0]
    assert row["barrier_dist_pct"] < 1.0
    assert row["wick_guard_blocked_no"] is True
    assert row["effective_min_edge_pct"] == 4.0 + TOUCH_BARRIER_EXTRA_MIN_EDGE_PCT
    assert row["action"] != "BET_NO"


def test_touch_down_skew_jump_diffusion_discount_reduces_overpricing() -> None:
    """深虚值 ETH Put (91.9% vs ATM 58%)：去跳跃折算后扩散 IV < 原始 Strike IV，触碰概率显著回落。"""
    now = datetime(2026, 12, 18, 20, 0, 0, tzinfo=timezone.utc)
    surf = _make_skewed_eth_surface(now)

    p = price_crypto_strike_from_surface(
        surface=surf,
        strike_usd=1200.0,
        payoff_type="TOUCH_DOWN",
        target_t_yr=13.37 / 365.0,
        vrp_ratio=1.0,
        monitoring_interval_hours=POLYMARKET_BINANCE_1M_HOURS,
    )
    assert p is not None
    assert p["atm_iv_p_pct"] < p["iv_p_pct"]
    expected_diff = round(p["atm_iv_p_pct"] + BARRIER_SKEW_DIFFUSION_WEIGHT * (p["iv_p_pct"] - p["atm_iv_p_pct"]), 2)
    assert abs(p["iv_diffusion_p_pct"] - expected_diff) <= 0.15
    assert p["iv_diffusion_p_pct"] < p["iv_p_pct"] - 15.0

    # 与“直接把未经折算的 91.9% 全塞进连续 GBM 反射”相比，概率必须显著降低避免虚高买 YES
    raw_flat_surf = {
        "currency": "ETH",
        "spot_price": 1498.0,
        "forward_price": 1498.0,
        "atm_iv": p["iv_p_pct"] / 100.0,
        "expiries": [
            {
                "t_yr": 13.37 / 365.0,
                "fwd": 1498.0,
                "atm_iv": p["iv_p_pct"] / 100.0,
                "points": [(1200.0, p["iv_p_pct"] / 100.0), (1500.0, p["iv_p_pct"] / 100.0)],
            }
        ],
    }
    p_unadjusted = price_crypto_strike_from_surface(
        surface=raw_flat_surf,
        strike_usd=1200.0,
        payoff_type="TOUCH_DOWN",
        target_t_yr=13.37 / 365.0,
        vrp_ratio=1.0,
        monitoring_interval_hours=POLYMARKET_BINANCE_1M_HOURS,
    )
    assert p_unadjusted is not None
    assert p["prob_yes"] < p_unadjusted["prob_yes"] - 0.10
    assert p["prob_yes"] < 0.14


def test_euro_digital_keeps_breeden_litzenberger_and_standard_tier() -> None:
    """欧式到期数字期权不受触碰盘插针护栏误伤，保持 Breeden-Litzenberger 与标准门槛。"""
    now = datetime(2026, 12, 18, 18, 0, 0, tzinfo=timezone.utc)
    surf = _make_skewed_btc_surface(now)
    end_dt = (now + timedelta(days=14)).isoformat(timespec="seconds")
    raw_mk = [
        {
            "id": "m_btc_euro_46k",
            "question": "Will Bitcoin be above $46,000 on January 1?",
            "endDate": end_dt,
            "outcomePrices": json.dumps(["0.65", "0.35"]),
            "clobTokenIds": json.dumps(["tok_eu_y", "tok_eu_n"]),
            "liquidityNum": 50000.0,
            "feesEnabled": True,
        }
    ]
    scan = scan_deribit_crypto_strike_opportunities(
        bankroll_usd=1000.0,
        min_edge_pct=4.0,
        fetch_clob_depth=True,
        surfaces_override={"BTC": surf},
        raw_markets_override=raw_mk,
        clob_books_override={"tok_eu_y": _fake_book(0.65), "tok_eu_n": _fake_book(0.35)},
        kline_transport=_flat_kline_tx,
        persist=False,
        now=now,
    )
    assert scan["matched_count"] == 1
    row = scan["rows"][0]
    assert row["payoff_type"] == "EURO_ABOVE"
    assert row["pricing_method"] == "BREEDEN_LITZENBERGER_SMILE"
    assert row["wick_guard_blocked_no"] is False
    assert row["effective_min_edge_pct"] == 4.0
    assert row["action"] == "BET_NO"
    # 欧式盘允许使用标准 4% 凯利封顶（可超过触碰盘 2% 上限）
    assert row["suggested_stake_usd"] > 0.0


def test_execute_entries_defense_in_depth_blocks_near_touch_no_and_caps_stake(tmp_path: Path) -> None:
    """二次防线：即使外部传入绕过扫描器的近端 TOUCH BET_NO，也必须硬拒；远处 TOUCH 仓位封顶 0.60x。"""
    now = datetime(2026, 12, 18, 18, 11, 0, tzinfo=timezone.utc)
    ledger = PredictionPaperLedger(ledger_path=tmp_path / "ledger.json", initial_capital=1000.0)
    end_dt = (now + timedelta(days=2)).isoformat(timespec="seconds")

    fake_scan = {
        "rows": [
            {
                "market_id": "near_touch_no_flag",
                "question": "Will Bitcoin reach $46,000?",
                "asset": "BTC",
                "underlying_symbol": "BTCUSDT",
                "payoff_type": "TOUCH_UP",
                "action": "BET_NO",
                "book_source": "CLOB_L2",
                "clob_depth_ok": True,
                "entry_price_prob": 0.30,
                "calibrated_prob_no": 0.45,
                "deribit_prob_yes": 0.55,
                "market_prob_yes": 0.70,
                "net_edge_pct": 12.0,
                "suggested_stake_usd": 35.0,
                "spot_price": 45694.0,
                "strike_usd": 46000.0,
                "wick_guard_blocked_no": True,
                "end_date": end_dt,
            },
            {
                "market_id": "near_touch_no_dist",
                "question": "Will Ethereum reach $1,600?",
                "asset": "ETH",
                "underlying_symbol": "ETHUSDT",
                "payoff_type": "TOUCH_UP",
                "action": "BET_NO",
                "book_source": "CLOB_L2",
                "clob_depth_ok": True,
                "entry_price_prob": 0.25,
                "calibrated_prob_no": 0.40,
                "deribit_prob_yes": 0.60,
                "market_prob_yes": 0.75,
                "net_edge_pct": 12.0,
                "suggested_stake_usd": 35.0,
                "spot_price": 1583.0,
                "strike_usd": 1600.0,
                "wick_guard_blocked_no": False,
                "end_date": end_dt,
            },
            {
                "market_id": "far_touch_yes_capped",
                "question": "Will Bitcoin reach $55,000?",
                "asset": "BTC",
                "underlying_symbol": "BTCUSDT",
                "payoff_type": "TOUCH_UP",
                "action": "BET_YES",
                "book_source": "CLOB_L2",
                "clob_depth_ok": True,
                "entry_price_prob": 0.30,
                "calibrated_prob_yes": 0.45,
                "deribit_prob_yes": 0.48,
                "market_prob_yes": 0.30,
                "net_edge_pct": 12.0,
                "suggested_stake_usd": 40.0,
                "spot_price": 45694.0,
                "strike_usd": 55000.0,
                "end_date": end_dt,
            },
        ]
    }
    from tests.quant_system.test_prediction_deribit_execution import add_synthetic_books

    add_synthetic_books(fake_scan, now)
    placed = execute_deribit_surface_paper_entries(
        fake_scan,
        ledger,
        max_deribit_open=3,
        max_single_stake_usd=40.0,
        require_clob_l2=True,
        now=now,
    )
    mids = [p["market_id"] for p in placed]
    assert "near_touch_no_flag" not in mids
    assert "near_touch_no_dist" not in mids
    assert mids == ["far_touch_yes_capped"]
    assert placed[0]["stake_usd"] <= 24.0  # 40.0 * 0.60
