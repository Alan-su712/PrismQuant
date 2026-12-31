"""Phase IX Lane 1 专杀回归测试：Deribit 定价硬伤根治、统一费率、障碍 5 档 L2 流式录制、伪套利封杀与校准熔断。"""

from __future__ import annotations

import json
import math
import urllib.parse
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from tests.quant_system.prediction_evidence import official_evidence
from quant_system.prediction.calibration_engine import (
    compute_online_brier_guard,
    compute_paired_skill_significance,
    fit_online_temperature_and_pooling,
)
from quant_system.prediction.combinatorial_arb import (
    _inspect_raw_event_submarkets,
    scan_combinatorial_arbitrage,
    scan_complete_set_arbs,
    scan_monotonicity_arbs,
)
from quant_system.prediction.deribit_options_pricer import (
    _normalize_deribit_surface,
    build_deribit_surface_from_rows,
    estimate_causal_realized_vol,
    parse_crypto_strike_question,
    price_crypto_strike_from_surface,
    scan_deribit_crypto_strike_opportunities,
)
from quant_system.prediction.l2_tick_recorder import (
    get_barrier_l2_recorder_stats,
    load_prediction_l2_snapshots,
    record_barrier_l2_snapshots,
    record_prediction_l2_snapshot,
)
from quant_system.prediction.superforecaster import (
    compute_polymarket_taker_fee_rate,
    evaluate_prediction_market,
    polymarket_dynamic_taker_fee_prob,
)
from quant_system.prediction.tail_carry import scan_tail_carry_opportunities


def test_unified_polymarket_taker_fee_contract() -> None:
    """固定压力参数在 0.50 美元处每份费用最高，边界概率和旧接口保持一致。"""
    assert abs(compute_polymarket_taker_fee_rate(0.50) - 0.015625) < 1e-9
    assert abs(polymarket_dynamic_taker_fee_prob(0.50) - 0.015625) < 1e-9
    assert compute_polymarket_taker_fee_rate(0.0) == 0.0
    assert compute_polymarket_taker_fee_rate(1.0) == 0.0
    assert compute_polymarket_taker_fee_rate(-0.3) == 0.0
    assert compute_polymarket_taker_fee_rate(1.8) == 0.0
    assert compute_polymarket_taker_fee_rate(float("nan")) == 0.0
    assert abs(compute_polymarket_taker_fee_rate(0.25) - compute_polymarket_taker_fee_rate(0.75)) < 1e-9


def test_deribit_one_touch_uses_true_spot_drift_and_bgk_correction() -> None:
    """One-Touch 必须基于真实现货 S_0（绝不用升水期货 fwd 误判 99.5%），并体现基差漂移与 BGK 离散修正。"""
    now = datetime(2026, 12, 1, 8, 0, 0, tzinfo=timezone.utc)
    # 期货升水至 101,500，但真实现货 index_price 仅 98,500，障碍为 100,000（尚未触及！）
    rows = []
    for k, iv in [(90000, 62.0), (95000, 58.0), (100000, 55.0), (105000, 56.0), (110000, 60.0)]:
        cp = "P" if k < 101500 else "C"
        rows.append({
            "instrument_name": f"BTC-31DEC26-{k}-{cp}",
            "mark_iv": iv,
            "underlying_price": 101500.0,
            "index_price": 98500.0,
            "open_interest": 25.0,
            "volume": 10.0,
            "best_bid": 0.02,
        })
    surf = build_deribit_surface_from_rows("BTC", rows, now=now)
    assert surf["spot_price"] == 98500.0
    assert surf["spot_source"] == "DERIBIT_INDEX_PRICE"

    p_hourly = price_crypto_strike_from_surface(
        surface=surf,
        strike_usd=100_000.0,
        payoff_type="TOUCH_UP",
        target_t_yr=15.0 / 365.0,
        vrp_ratio=0.90,
        monitoring_interval_hours=1.0,
    )
    assert p_hourly is not None
    # 现货 98,500 < 障碍 100,000，绝不可因 fwd=101,500 而误判 99.5%！
    assert p_hourly["prob_yes"] < 0.95
    assert p_hourly["spot_price"] == 98500.0
    assert p_hourly["r_minus_q"] > 0.0

    # BGK 离散监控修正：连续(0h) > 小时频(1h) > 日频(24h)
    p_cont = price_crypto_strike_from_surface(
        surface=surf,
        strike_usd=100_000.0,
        payoff_type="TOUCH_UP",
        target_t_yr=15.0 / 365.0,
        vrp_ratio=0.90,
        monitoring_interval_hours=0.0,
    )
    p_daily = price_crypto_strike_from_surface(
        surface=surf,
        strike_usd=100_000.0,
        payoff_type="TOUCH_UP",
        target_t_yr=15.0 / 365.0,
        vrp_ratio=0.90,
        monitoring_interval_hours=24.0,
    )
    assert p_cont is not None and p_daily is not None
    assert p_cont["prob_yes"] > p_hourly["prob_yes"] > p_daily["prob_yes"]

    # 仅当真实现货 >= 障碍时才判已触及 99.5%
    p_hit = price_crypto_strike_from_surface(
        surface=surf,
        strike_usd=98_000.0,
        payoff_type="TOUCH_UP",
        target_t_yr=15.0 / 365.0,
        vrp_ratio=0.90,
    )
    assert p_hit is not None and p_hit["prob_yes"] == 0.995


def test_deribit_zombie_filter_otm_preference_no_arb_and_fail_closed() -> None:
    """过滤僵尸合约、优先 OTM 期权、拦截负密度蝴蝶套利，且缺失 t_yr/atm_iv 绝不静默 0.04/0.55。"""
    now = datetime(2026, 12, 1, 8, 0, 0, tzinfo=timezone.utc)
    rows = [
        # 2 条真正僵尸合约：(open_interest=0 & volume=0) / best_bid=0
        {"instrument_name": "BTC-18DEC26-90000-P", "mark_iv": 180.0, "underlying_price": 100000.0, "open_interest": 0.0, "volume": 0.0, "best_bid": 0.01},
        {"instrument_name": "BTC-18DEC26-105000-C", "mark_iv": 200.0, "underlying_price": 100000.0, "open_interest": 10.0, "volume": 5.0, "best_bid": 0.0},
        # 正常远月/OTM 节点：open_interest=25 > 0 & best_bid=0.02 > 0，仅 24h volume=0 绝不得被误杀！
        {"instrument_name": "BTC-18DEC26-110000-C", "mark_iv": 56.0, "underlying_price": 100000.0, "open_interest": 25.0, "volume": 0.0, "best_bid": 0.02},
        # 有效 K=95000 < F：同时有 OTM Put (58%) 与 ITM Call (95%)，必须只取 OTM Put！
        {"instrument_name": "BTC-18DEC26-95000-P", "mark_iv": 58.0, "underlying_price": 100000.0, "open_interest": 50.0, "volume": 20.0, "best_bid": 0.02},
        {"instrument_name": "BTC-18DEC26-95000-C", "mark_iv": 95.0, "underlying_price": 100000.0, "open_interest": 50.0, "volume": 20.0, "best_bid": 0.05},
        # 有效 K=100000 >= F：同时有 OTM Call (52%) 与 ITM Put (88%)，必须只取 OTM Call！
        {"instrument_name": "BTC-18DEC26-100000-C", "mark_iv": 52.0, "underlying_price": 100000.0, "open_interest": 80.0, "volume": 30.0, "best_bid": 0.03},
        {"instrument_name": "BTC-18DEC26-100000-P", "mark_iv": 88.0, "underlying_price": 100000.0, "open_interest": 80.0, "volume": 30.0, "best_bid": 0.03},
        {"instrument_name": "BTC-18DEC26-105000-C", "mark_iv": 55.0, "underlying_price": 100000.0, "open_interest": 40.0, "volume": 15.0, "best_bid": 0.01},
    ]
    surf = build_deribit_surface_from_rows("BTC", rows, now=now)
    assert surf["filtered_zombie_count"] == 2
    pts = dict(surf["expiries"][0]["points"])
    assert abs(pts[95000.0] - 0.58) < 1e-6
    assert abs(pts[100000.0] - 0.52) < 1e-6
    assert abs(pts[110000.0] - 0.56) < 1e-6

    # 缺失 t_yr 的曲面点必须跳过（绝不静默回退 0.04），空曲面 atm_iv 必须为 None（绝不回退 0.55）
    bad_norm = _normalize_deribit_surface({
        "spot_price": 100000.0,
        "expiries": [{"forward_price": 100000.0, "points": [(100000.0, 0.55)]}],
    })
    assert bad_norm["expiries"] == []
    assert bad_norm["atm_iv"] is None
    assert price_crypto_strike_from_surface(
        surface=bad_norm, strike_usd=100000.0, payoff_type="EURO_ABOVE", target_t_yr=0.04
    ) is None

    # 构造极端凹陷负密度蝴蝶套利微笑（59.7k=95%, 60.0k=10%, 60.3k=95%）：Breeden-Litzenberger 必须 Fail-Closed 返回 None
    neg_density_surf = {
        "currency": "BTC",
        "spot_price": 60000.0,
        "forward_price": 60000.0,
        "atm_iv": 0.50,
        "expiries": [{
            "t_yr": 10.0 / 365.0,
            "forward_price": 60000.0,
            "points": [(59700.0, 0.95), (60000.0, 0.10), (60300.0, 0.95)],
        }],
    }
    assert price_crypto_strike_from_surface(
        surface=neg_density_surf,
        strike_usd=60000.0,
        payoff_type="EURO_ABOVE",
        target_t_yr=10.0 / 365.0,
        vrp_ratio=1.0,
    ) is None


def test_deribit_question_regex_blocks_range_and_race_and_vrp_passes_endtime() -> None:
    """拦截区间盘与先后竞速盘；因果 RV 显式传 endTime 并按 7d/14d/30d 期限窗口匹配 VRP。"""
    assert parse_crypto_strike_question("Will Bitcoin be between $90,000 and $100,000 on June 30?", "2026-06-30T08:00:00Z") is None
    assert parse_crypto_strike_question("Will BTC price settle $95,000 - $105,000 on June 30?", "2026-06-30T08:00:00Z") is None
    assert parse_crypto_strike_question("Will Bitcoin hit $120,000 before $80,000?", "2026-06-30T08:00:00Z") is None
    assert parse_crypto_strike_question("Will ETH reach $5,000 before dipping to $2,000?", "2026-06-30T08:00:00Z") is None
    valid = parse_crypto_strike_question("Will Bitcoin reach $120,000 before June 30?", "2026-06-30T08:00:00Z")
    assert valid is not None and valid["payoff_type"] == "TOUCH_UP" and valid["strike_usd"] == 120000.0

    # 验证因果 RV 显式传入 endTime 且排除未来 K 线
    as_of = datetime(2026, 6, 15, 12, 0, 0, tzinfo=timezone.utc)
    expected_end_ms = int(as_of.timestamp() * 1000)
    captured_qs: list[dict[str, list[str]]] = []

    def _kline_tx(method: str, url: str, headers: dict, body: Any, timeout: float) -> bytes:
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        captured_qs.append(qs)
        lim = int((qs.get("limit") or ["170"])[0])
        bars = []
        base_ms = expected_end_ms - lim * 3_600_000
        px = 100_000.0
        for i in range(lim):
            oms = base_ms + i * 3_600_000
            px *= 1.003 if (i % 2 == 0) else 0.997
            bars.append([oms, str(px), str(px), str(px), str(px), "10", oms + 3_599_999])
        # 追加一根未来未闭合极端跳变 K 线，必须被严格忽略
        bars.append([expected_end_ms + 3_600_000, "100000", "250000", "100000", "250000", "10", expected_end_ms + 7_199_999])
        return json.dumps(bars).encode("utf-8")

    rv14 = estimate_causal_realized_vol("BTC", window_days=14, transport=_kline_tx, now=as_of)
    assert rv14 is not None and 0.15 <= rv14 <= 0.60
    assert captured_qs[-1]["endTime"] == [str(expected_end_ms)]
    assert int(captured_qs[-1]["limit"][0]) >= 14 * 24

    # 验证 scan 按到期天数分别匹配 7d / 30d 期限 VRP 窗口并扣统一动态费率
    surf = {
        "currency": "BTC",
        "spot_price": 100_000.0,
        "forward_price": 100_500.0,
        "atm_iv": 0.55,
        "expiries": [
            {"t_yr": 7.0 / 365.0, "forward_price": 100_100.0, "points": [(95000.0, 0.56), (100000.0, 0.54), (105000.0, 0.55)]},
            {"t_yr": 30.0 / 365.0, "forward_price": 100_800.0, "points": [(95000.0, 0.58), (100000.0, 0.56), (105000.0, 0.57)]},
        ],
    }
    captured_qs.clear()
    scan = scan_deribit_crypto_strike_opportunities(
        surfaces_override={"BTC": surf},
        raw_markets_override=[
            {
                "id": "m_5d",
                "question": "Will Bitcoin be above $100,000 on June 20?",
                "endDate": (as_of + timedelta(days=5)).isoformat(),
                "outcomePrices": '["0.30", "0.70"]',
                "clobTokenIds": '["t5y", "t5n"]',
                "liquidityNum": 30_000.0,
                "feesEnabled": True,
            },
            {
                "id": "m_28d",
                "question": "Will Bitcoin be above $100,000 on July 13?",
                "endDate": (as_of + timedelta(days=28)).isoformat(),
                "outcomePrices": '["0.30", "0.70"]',
                "clobTokenIds": '["t28y", "t28n"]',
                "liquidityNum": 30_000.0,
                "feesEnabled": True,
            },
        ],
        clob_books_override={
            "t5y": {"best_bid": 0.49, "best_ask": 0.50, "asks": [{"price": 0.50, "size": 500}], "bids": [{"price": 0.49, "size": 500}]},
            "t5n": {"best_bid": 0.49, "best_ask": 0.50, "asks": [{"price": 0.50, "size": 500}], "bids": [{"price": 0.49, "size": 500}]},
            "t28y": {"best_bid": 0.49, "best_ask": 0.50, "asks": [{"price": 0.50, "size": 500}], "bids": [{"price": 0.49, "size": 500}]},
            "t28n": {"best_bid": 0.49, "best_ask": 0.50, "asks": [{"price": 0.50, "size": 500}], "bids": [{"price": 0.49, "size": 500}]},
        },
        kline_transport=_kline_tx,
        persist=False,
        now=as_of,
    )
    by_id = {r["market_id"]: r for r in scan["rows"]}
    assert by_id["m_5d"]["vrp_window_days"] == 7
    assert by_id["m_28d"]["vrp_window_days"] == 30
    assert by_id["m_5d"]["fee_per_share_usd"] == .015625
    assert by_id["m_5d"]["taker_fee_pct"] == 3.125
    assert by_id["m_5d"]["fee_verified"] is False
    assert all(q["endTime"] == [str(expected_end_ms)] for q in captured_qs)


def test_barrier_l2_recorder_top5_stats_and_streaming_deque_tail(tmp_path: Path) -> None:
    """障碍 5 档 L2 截断录制、统计接口与流式 deque(maxlen=limit) 尾部读取（short|barrier|all）。"""
    t0 = datetime(2026, 12, 5, 10, 0, 0, tzinfo=timezone.utc)
    # 构造 8 档订单簿，录制时必须截断为前 5 档
    bids_8 = [{"price": round(0.49 - i * 0.01, 2), "size": 100 + i} for i in range(8)]
    asks_8 = [{"price": round(0.51 + i * 0.01, 2), "size": 120 + i} for i in range(8)]

    res_b = record_barrier_l2_snapshots(
        [
            {
                "market_id": "pm_btc_100k",
                "asset": "BTC",
                "payoff_type": "TOUCH_UP",
                "strike_usd": 100000.0,
                "book_source": "CLOB_L2",
                "bids_yes": bids_8,
                "asks_yes": asks_8,
            }
        ],
        surfaces={"BTC": {"spot_price": 98500.0, "atm_iv_pct": 54.2, "vrp_ratio": 0.89}},
        base_dir=tmp_path,
        now_utc=t0,
    )
    assert res_b["ok"] is True and res_b["recorded"] == 1
    assert res_b["file"] == "barrier_l2_2026-12-05.jsonl.gz"

    stats = get_barrier_l2_recorder_stats(base_dir=tmp_path)
    assert stats["files_count"] == 1
    assert stats["total_bytes"] > 0
    assert stats["latest_file"] == "barrier_l2_2026-12-05.jsonl.gz"
    assert stats["recent_records_count"] == 1
    assert stats["latest_frame_records"] == 1

    # 额外写 15 帧 short L2 与 15 帧 barrier L2，验证 category 分类与 deque(maxlen=5) 尾部读取
    for i in range(15):
        record_prediction_l2_snapshot(
            [{"market_id": f"short_{i}", "is_crypto_short": True, "book_source": "CLOB_L2", "spot_price": 98000.0 + i}],
            now=t0 + timedelta(seconds=i + 1),
            snapshots_dir=tmp_path,
        )
        record_barrier_l2_snapshots(
            [{"market_id": f"bar_{i}", "asset": "BTC", "bids": bids_8, "asks": asks_8}],
            surfaces={"BTC": {"spot_price": 98500.0 + i}},
            base_dir=tmp_path,
            now_utc=t0 + timedelta(seconds=i + 1),
        )

    bar_tail = load_prediction_l2_snapshots(tmp_path, max_frames=5, category="barrier")
    assert len(bar_tail) == 5
    assert [f["markets"][0]["market_id"] for f in bar_tail] == ["bar_10", "bar_11", "bar_12", "bar_13", "bar_14"]
    assert len(bar_tail[-1]["markets"][0]["bids"]) == 5
    assert len(bar_tail[-1]["markets"][0]["asks"]) == 5
    assert bar_tail[-1]["markets"][0]["spot_price"] == 98514.0

    short_tail = load_prediction_l2_snapshots(tmp_path, max_frames=4, category="short")
    assert len(short_tail) == 4
    assert short_tail[-1]["markets"][0]["market_id"] == "short_14"

    all_frames = load_prediction_l2_snapshots(tmp_path, max_frames=100, category="all")
    assert len(all_frames) == 31


def test_combinatorial_arb_blocks_pseudo_complete_set_and_unnested_calendar() -> None:
    """绝不静默丢弃 <0.5c 冷门腿；丢腿/已结腿/negRiskAugmented 强制不可执行；跨期限未证明嵌套拒批。"""
    # 1) <0.5c 冷门腿绝不静默丢弃
    ev_micro = {
        "id": "ev_micro",
        "title": "Micro Leg Test",
        "negRisk": True,
        "markets": [
            {"id": "m1", "question": "A", "outcomePrices": '["0.50","0.50"]', "clobTokenIds": '["y1","n1"]', "liquidityNum": 5000},
            {"id": "m2", "question": "B", "outcomePrices": '["0.49","0.51"]', "clobTokenIds": '["y2","n2"]', "liquidityNum": 5000},
            {"id": "m3", "question": "C", "outcomePrices": '["0.002","0.998"]', "clobTokenIds": '["y3","n3"]', "liquidityNum": 5000},
        ],
    }
    insp = _inspect_raw_event_submarkets(ev_micro)
    assert len(insp["submarkets"]) == 3
    assert insp["dropped_submarkets_count"] == 0
    assert insp["micro_prob_legs_count"] == 1

    # 2) 存在已提前结算腿或 negRiskAugmented 动态增腿时，必须 complete_set_valid=False, executable=False
    ev_aug = {
        "id": "ev_aug",
        "title": "Augmented NegRisk",
        "negRisk": True,
        "negRiskAugmented": True,
        "markets": [
            {"id": "a1", "question": "A", "outcomePrices": '["0.20","0.80"]', "bestAsk": 0.20, "clobTokenIds": '["ay1","an1"]', "liquidityNum": 5000},
            {"id": "a2", "question": "B", "outcomePrices": '["0.30","0.70"]', "bestAsk": 0.30, "clobTokenIds": '["ay2","an2"]', "liquidityNum": 5000},
            {"id": "a3", "question": "C", "outcomePrices": '["0.30","0.70"]', "bestAsk": 0.30, "clobTokenIds": '["ay3","an3"]', "liquidityNum": 5000},
            {"id": "a4_settled", "question": "D", "closed": True, "outcomePrices": '["0.0","1.0"]', "clobTokenIds": '["ay4","an4"]', "liquidityNum": 5000},
        ],
    }
    arbs_aug = scan_complete_set_arbs([ev_aug], require_clob_all_legs=False)
    assert len(arbs_aug) >= 1
    for item in arbs_aug:
        assert item["complete_set_valid"] is False
        assert item["executable"] is False
        assert item["dropped_submarkets_count"] >= 1
        assert item["observe_only"] is True

    # 3) CALENDAR_MONOTONICITY：缺失观察起始日或 start_B > start_A 必须 executable=False；严格嵌套才放行
    ev_unnested = [{
        "id": "ev_cal_bad",
        "title": "Unnested Calendar",
        "markets": [
            {
                "id": "c_mar",
                "question": "Will Bitcoin reach $100,000 before March 31?",
                "startDate": "2026-01-01T00:00:00Z",
                "endDate": "2026-03-31T23:59:00Z",
                "resolutionSource": "Binance BTC/USDT",
                "outcomePrices": '["0.70","0.30"]',
                "bestBid": 0.69,
                "bestAsk": 0.70,
                "liquidityNum": 10000.0,
            },
            {
                "id": "c_jun_late_start",
                "question": "Will Bitcoin reach $100,000 before June 30?",
                "startDate": "2026-04-01T00:00:00Z",  # 晚于 A 开始，绝非嵌套！
                "endDate": "2026-06-30T23:59:00Z",
                "resolutionSource": "Binance BTC/USDT",
                "outcomePrices": '["0.45","0.55"]',
                "bestBid": 0.44,
                "bestAsk": 0.45,
                "liquidityNum": 10000.0,
            },
        ],
    }]
    res_bad = scan_monotonicity_arbs(ev_unnested, require_clob_all_legs=False)
    assert len(res_bad) == 1
    assert res_bad[0]["arb_type"] == "CALENDAR_MONOTONICITY"
    assert res_bad[0]["window_nested_verified"] is False
    assert res_bad[0]["executable"] is False
    assert res_bad[0]["observe_only"] is True

    # 严格嵌套（start_B <= start_A 且同结算源）时才可判为可执行，但顶层与单项仍默认 observe_only=True
    ev_nested = [{
        "id": "ev_cal_ok",
        "title": "Nested Calendar",
        "markets": [
            {
                "id": "n_mar",
                "question": "Will Bitcoin reach $100,000 before March 31?",
                "startDate": "2026-01-01T00:00:00Z",
                "endDate": "2026-03-31T23:59:00Z",
                "resolutionSource": "Binance BTC/USDT",
                "outcomePrices": '["0.72","0.28"]',
                "bestBid": 0.71,
                "bestAsk": 0.72,
                "liquidityNum": 10000.0,
            },
            {
                "id": "n_jun",
                "question": "Will Bitcoin reach $100,000 before June 30?",
                "startDate": "2026-01-01T00:00:00Z",
                "endDate": "2026-06-30T23:59:00Z",
                "resolutionSource": "Binance BTC/USDT",
                "outcomePrices": '["0.40","0.60"]',
                "bestBid": 0.39,
                "bestAsk": 0.40,
                "liquidityNum": 10000.0,
            },
        ],
    }]
    full_scan = scan_combinatorial_arbitrage(
        raw_events=ev_nested,
        fetch_clob_depth=False,
        require_clob_all_legs=False,
        persist=False,
    )
    assert full_scan["observe_only"] is True
    assert full_scan["executable_count"] == 0 and len(full_scan["opportunities"]) == 1
    op = full_scan["opportunities"][0]
    assert not op["executable"] and op["guaranteed_roi_pct"] is None and op["hypothetical_roi_pct"] > 0
    assert op["window_nested_verified"] is True
    assert op["observe_only"] is True
    # 校验使用统一费率 0.0625*p*(1-p)
    exp_fee = compute_polymarket_taker_fee_rate(0.29) + compute_polymarket_taker_fee_rate(0.40)
    assert abs(op["taker_fee_per_unit"] - exp_fee) < 1e-5


def test_superforecaster_offline_no_llm_baseline_and_tail_carry_observe_only(tmp_path: Path) -> None:
    """离线无 LLM 停止拉偏市场价（MARKET_BASELINE_NO_LLM, edge=0.0, actionable=False）；tail_carry 统一费率且默认 observe_only。"""
    ev = evaluate_prediction_market(
        {
            "market_id": "macro_fed_cut",
            "question": "Will the Fed cut interest rates in June?",
            "market_prob_yes": 0.78,
            "spread_prob": 0.01,
            "liquidity_usd": 50_000.0,
            "days_to_expiry": 20.0,
        },
        use_llm=False,
    )
    assert ev["model_source"] == "MARKET_BASELINE_NO_LLM"
    assert ev["calibrated_prob_yes"] == 0.78
    assert ev["edge"] == 0.0
    assert ev["net_edge_pct"] == 0.0
    assert ev["action"] == "PASS"
    assert ev["actionable"] is False

    ref_now = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)
    tc = scan_tail_carry_opportunities(
        raw_markets_override=[{
            "id": "m_tc_fee",
            "question": "Will BTC stay above $50,000?",
            "resolutionSource": "Chainlink BTC/USD",
            "description": "Official settlement using Chainlink spot price.",
            "endDate": (ref_now + timedelta(days=5)).isoformat(),
            "outcomePrices": '["0.96", "0.04"]',
            "clobTokenIds": '["tc_y", "tc_n"]',
            "liquidityNum": 30_000.0,
            "feesEnabled": True,
        }],
        clob_books_override={
            "tc_y": {"asks": [{"price": "0.96", "size": "500"}], "bids": [{"price": "0.95", "size": "500"}]}
        },
        persist=False,
        now=ref_now,
    )
    assert tc["observe_only"] is True
    assert len(tc["rows"]) == 1
    assert tc["rows"][0]["observe_only"] is True
    assert tc["rows"][0]["fee_per_share_usd"] == compute_polymarket_taker_fee_rate(.96)
    assert tc["rows"][0]["taker_fee_pct"] == .25
    assert tc["rows"][0]["fee_verified"] is False


def test_calibration_pillar_isolation_causal_sort_circuit_breaker_and_block_bootstrap() -> None:
    """校准按支柱物理隔离 + 无条件因果排序 + BSS<=-0.10 熔断停机 + Block Bootstrap 修复零方差误判。"""
    t0 = datetime(2024, 12, 1, 0, 0, tzinfo=timezone.utc)
    # 故意打乱两个自动策略的结算顺序。
    mixed: list[dict[str, Any]] = []
    for i in range(15):
        ts_5m = (t0 + timedelta(hours=15 - i)).isoformat()
        mixed.append({
            **official_evidence(i, datetime.fromisoformat(ts_5m), pillar="LEGACY_5M", won=False, price=.56),
            "is_crypto_short": True,
            "raw_model_prob_side": 0.85,
            "calibrated_prob_side": 0.85,
            "mid_market_prob_side": 0.55,
            "outcome_won": False,
            "model_brier": 0.7225,
            "market_brier": 0.3025,
            "brier_available_utc": ts_5m,
        })
        ts_der = (t0 + timedelta(days=2, hours=15 - i)).isoformat()
        mixed.append({
            **official_evidence(15 + i, datetime.fromisoformat(ts_der), price=.56),
            "is_crypto_short": False,
            "raw_model_prob_side": 0.82,
            "calibrated_prob_side": 0.80,
            "mid_market_prob_side": 0.55,
            "outcome_won": True,
            "model_brier": 0.04,
            "market_brier": 0.2025,
            "brier_available_utc": ts_der,
        })

    # 默认隔离绝不混洗 30 笔（最新记录属于 DERIBIT_SURFACE，应仅取 DERIBIT_SURFACE 的 15 笔）
    fit_default = fit_online_temperature_and_pooling({"settled": mixed})
    assert fit_default["isolated_by_pillar"] is True
    assert fit_default["strategy_pillar"] == "DERIBIT_SURFACE"
    assert fit_default["sample_count"] == 15

    fit_5m = fit_online_temperature_and_pooling({"settled": mixed}, strategy_pillar="LEGACY_5M")
    assert fit_5m["strategy_pillar"] == "LEGACY_5M"
    assert fit_5m["sample_count"] == 15

    # 即使 as_of_utc=None，也按 brier_available_utc 因果排序后再取最近 25 笔：
    # 放入 25 笔较早的优秀样本 + 25 笔较晚的崩坏样本（故意把崩坏样本排在列表前面），排序后最近 25 笔必须是崩坏样本 -> 触发熔断！
    early_good = [
        {
            **official_evidence(i, t0 + timedelta(hours=i)),
            "mid_market_prob_side": 0.5,
            "calibrated_prob_side": 0.85,
            "outcome_won": True,
            "model_brier": 0.0225,
            "market_brier": 0.25,
            "brier_available_utc": (t0 + timedelta(hours=i)).isoformat(),
        }
        for i in range(25)
    ]
    late_bad = [
        {
            **official_evidence(i + 25, t0 + timedelta(days=5, hours=i), won=False),
            "mid_market_prob_side": 0.45,
            "calibrated_prob_side": 0.60,
            "outcome_won": False,
            "model_brier": 0.36,
            "market_brier": 0.2025,
            "brier_available_utc": (t0 + timedelta(days=5, hours=i)).isoformat(),
        }
        for i in range(25)
    ]
    guard_halt = compute_online_brier_guard({"settled": late_bad + early_good}, strategy_pillar="DERIBIT_SURFACE")
    assert guard_halt["status"] == "CIRCUIT_BREAKER_HALT"
    assert guard_halt["kelly_scale_mult"] == 0.0
    assert guard_halt["circuit_breaker_tripped"] is True
    assert guard_halt["brier_skill_score"] <= -0.10

    # Block Bootstrap：
    # 1) 零方差退化样本（std_d < 1e-12）绝不误赋 p=0.0
    const_rows = [
        {
            "strategy_pillar": "DERIBIT_SURFACE",
            "model_brier": 0.10,
            "market_brier": 0.20,
            "brier_available_utc": (t0 + timedelta(days=i)).isoformat(),
        }
        for i in range(20)
    ]
    sig_const = compute_paired_skill_significance(const_rows)
    assert sig_const["degenerate_zero_variance"] is True
    assert sig_const["p_value"] == 1.0
    assert sig_const["significant_outperform"] is False

    # 2) 同日 30 笔高相关连单聚成 1 个日簇 -> 必须拒判显著
    same_day_rows = [
        {
            "strategy_pillar": "DERIBIT_SURFACE",
            "model_brier": 0.08 + (i % 5) * 0.01,
            "market_brier": 0.25,
            "brier_available_utc": (t0 + timedelta(minutes=i)).isoformat(),
        }
        for i in range(30)
    ]
    sig_same_day = compute_paired_skill_significance(same_day_rows)
    assert sig_same_day["n_clusters"] == 1
    assert sig_same_day["significant_outperform"] is False

    # 3) 跨 10 个独立日期簇且稳定跑赢市场 -> Block Bootstrap 应判定显著胜出
    multi_day_rows = [
        {
            "strategy_pillar": "DERIBIT_SURFACE",
            "model_brier": 0.07 + (d % 4) * 0.015,
            "market_brier": 0.24 + (k % 3) * 0.01,
            "brier_available_utc": (t0 + timedelta(days=d, hours=k)).isoformat(),
        }
        for d in range(10)
        for k in range(3)
    ]
    sig_multi = compute_paired_skill_significance(multi_day_rows, n_boot=400, seed=42)
    assert sig_multi["bootstrap_mode"] == "CLUSTER_BLOCK"
    assert sig_multi["n_clusters"] == 10
    assert sig_multi["significant_outperform"] is True
    assert sig_multi["ci95_high"] < 0.0
    assert math.isfinite(sig_multi["p_value"]) and sig_multi["p_value"] < 0.05
