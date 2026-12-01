"""PrismChronos v1.0 底层系统架构与三大原创加密量化技术全维度验收测试套件。"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

from quant_system.__main__ import main as cli_main
from quant_system.prism_core.alpha_x.feature_bus import MultiTimeframeFeatures
from quant_system.prism_core.chronos_kernel import (
    CHRONOS_EPOCH_OFFSET_US,
    WAL_HEADER_SIZE,
    WAL_RECORD_SIZE,
    BinaryWALWriter,
    CrossVenueClockSkewCalibrator,
    CrossVenueHawkesEngine,
    DeterministicReplayState,
    HybridLogicalClock,
    JumpDiffusionOUFundingController,
    LiquidationCascadeField,
    TensorAlphaRouter,
    VenueQuoteSample,
    ZeroCopyWALReader,
    build_live_chronos_telemetry,
    build_record_batch_from_dicts,
    isolated_liquidation_price,
    merge_causal_multivenue_events,
    pack_hlc,
    run_chronos_ablation_suite,
    unpack_hlc,
)


def test_hlc_monotonicity_and_cross_venue_clock_skew_calibration() -> None:
    """验证 64-bit HLC 严格全序单调性，以及跨所时钟漂移校准绝不产生未来数据穿越。"""
    clock = HybridLogicalClock(initial_unix_us=CHRONOS_EPOCH_OFFSET_US + 50_000_000)
    # 同一物理微秒连续打入 100 个事件，HLC 必须严格单调递增
    fixed_us = CHRONOS_EPOCH_OFFSET_US + 60_000_000
    stamps = [clock.now(wall_us=fixed_us) for _ in range(100)]
    assert all(stamps[i + 1] > stamps[i] for i in range(len(stamps) - 1))
    us_last, seq_last = unpack_hlc(stamps[-1])
    assert us_last == fixed_us
    assert seq_last == 99

    # 模拟 Bybit 服务器时钟超前本机 80ms (80,000 us)，校准后事件时间绝不允许超越本机实际收到时间 recv_us
    raw_events = [
        {"venue": "binance", "exchange_us": fixed_us + 1_000, "recv_us": fixed_us + 5_000, "seq": 1},
        {"venue": "bybit", "exchange_us": fixed_us + 85_000, "recv_us": fixed_us + 5_100, "seq": 2},
        {"venue": "okx", "exchange_us": fixed_us + 1_200, "recv_us": fixed_us + 5_200, "seq": 3},
    ]
    merged = merge_causal_multivenue_events(raw_events)
    assert len(merged) == 3
    assert all(merged[i + 1]["hlc"] > merged[i]["hlc"] for i in range(2))
    for ev in merged:
        assert ev["aligned_us"] <= ev["recv_us"]


def test_binary_wal_zero_copy_bit_exact_replay_and_corruption_detection(tmp_path: Path) -> None:
    """验证 64-Byte .pqwal 零拷贝读写、HLC 二分切片 Bit-Exact 重放，以及单比特翻转 100% 检出。"""
    wal_file = tmp_path / "test_stream.pqwal"
    clock = HybridLogicalClock(initial_unix_us=CHRONOS_EPOCH_OFFSET_US + 1_000_000)
    events = []
    for i in range(512):
        events.append(
            {
                "hlc": clock.now(wall_us=CHRONOS_EPOCH_OFFSET_US + 1_000_000 + i * 250),
                "venue": ("binance", "bybit", "okx")[i % 3],
                "symbol": "BTCUSDT",
                "px_primary": 60000.0 + i * 0.5,
                "px_secondary": 60000.5 + i * 0.5,
                "px_reference": 60000.25 + i * 0.5,
                "notional_usd": 25000.0 + i * 10.0,
                "metric_a": 0.01,
                "metric_b": 1.2,
            }
        )
    batch = build_record_batch_from_dicts(events, clock=clock)
    with BinaryWALWriter(wal_file, overwrite=True) as writer:
        writer.append_batch(batch)

    assert wal_file.stat().st_size == WAL_HEADER_SIZE + 512 * WAL_RECORD_SIZE
    live_digest = DeterministicReplayState().replay_array(batch[100:300]).state_digest_sha256()

    with ZeroCopyWALReader(wal_file) as reader:
        assert len(reader) == 512
        integ = reader.verify_integrity()
        assert integ["ok"] is True
        assert integ["corrupted_frames"] == 0
        assert integ["hlc_monotonic"] is True

        sub = reader.slice_by_hlc(int(batch[100]["hlc"]), int(batch[299]["hlc"]))
        replay_digest = DeterministicReplayState().replay_array(sub).state_digest_sha256()
        del sub
    assert replay_digest == live_digest

    # 篡改第 10 帧 payload 中的 1 个比特，验证 SIMD 帧校验器精准检出损坏
    raw_bytes = bytearray(wal_file.read_bytes())
    flip_offset = WAL_HEADER_SIZE + 10 * WAL_RECORD_SIZE + 20
    raw_bytes[flip_offset] ^= 0x01
    corrupted_file = tmp_path / "corrupted.pqwal"
    corrupted_file.write_bytes(bytes(raw_bytes))

    with ZeroCopyWALReader(corrupted_file) as bad_reader:
        bad_integ = bad_reader.verify_integrity()
        assert bad_integ["ok"] is False
        assert bad_integ["corrupted_frames"] == 1


def test_cross_venue_hawkes_leader_detection_and_unabsorbed_dislocation() -> None:
    """验证跨所互激 Hawkes 传递熵能识别真实领涨所，且在三所已同步重定价时零幻觉漂移。"""
    eng = CrossVenueHawkesEngine("ETHUSDT", ("binance", "bybit", "okx"))
    ts = 1_000.0
    rng = np.random.default_rng(7)
    px = 2500.0

    # 构造 Binance 持续领先 Bybit / OKX 1 拍发现价格的因果序列
    prev_px = px
    for _ in range(160):
        ts += 100.0
        shock = float(rng.choice([-1.0, 1.0]) * 8.0)
        new_px = px * (1.0 + shock / 10_000.0)
        eng.ingest_quote(VenueQuoteSample("binance", ts, new_px * 0.9999, new_px * 1.0001, 200_000, 200_000, shock * 15_000))
        eng.ingest_quote(VenueQuoteSample("bybit", ts + 10, prev_px * 0.9999, prev_px * 1.0001, 100_000, 100_000, 0.0))
        eng.ingest_quote(VenueQuoteSample("okx", ts + 15, prev_px * 0.9999, prev_px * 1.0001, 100_000, 100_000, 0.0))
        prev_px = new_px
        px = new_px

    te = eng.compute_transfer_entropy_matrix()
    assert np.all(te >= 0.0)
    snap = eng.evaluate("bybit")
    assert snap.leader_venue == "binance"
    assert snap.information_shares["binance"] > snap.information_shares["bybit"]

    # 当 Binance 突发大跌而 Bybit 尚未下跌时，必须触发挂买单撤单护盾
    crash_px = px * 0.9975
    ts += 100.0
    eng.ingest_quote(VenueQuoteSample("binance", ts, crash_px * 0.9999, crash_px * 1.0001, 250_000, 250_000, -300_000.0))
    eng.ingest_quote(VenueQuoteSample("bybit", ts + 10, px * 0.9999, px * 1.0001, 100_000, 100_000, 0.0))
    alert_snap = eng.evaluate("bybit")
    assert alert_snap.dislocation_bps < -5.0
    assert alert_snap.cancel_resting_bid is True


def test_liquidation_cascade_field_conservation_and_phase_transitions() -> None:
    """验证强平级联场的价格扫荡湮灭守恒律、超临界相变与爆仓耗尽真空反转。"""
    p_long_20x = isolated_liquidation_price(50_000.0, 20.0, is_long=True)
    p_short_20x = isolated_liquidation_price(50_000.0, 20.0, is_long=False)
    assert p_long_20x < 50_000.0 < p_short_20x

    field = LiquidationCascadeField("BTCUSDT")
    field.seed_equilibrium_open_interest(mark_price=50_000.0, open_interest_usd=10_000_000.0, funding_8h_pct=0.01)
    init_diag = field.diagnose(mark_price=50_000.0, lob_bid_depth_usd=90_000.0, lob_ask_depth_usd=90_000.0)
    assert init_diag.phase_regime == "SUBCRITICAL_NEUTRAL"

    # 连续大额高杠杆做多堆叠 OI -> 下方多头强平燃料显著增加，向下破位时触发 SUPERCRITICAL_DOWN
    for _ in range(8):
        field.step_bar_or_tick(
            mark_price=50_000.0,
            open_interest_usd=float(field._prev_oi_usd or 10_000_000.0) + 3_500_000.0,
            taker_cvd_ratio=1.45,
            funding_8h_pct=0.06,
            atr_pct=0.6,
        )
    sc_diag = field.diagnose(
        mark_price=49_850.0,
        lob_bid_depth_usd=70_000.0,
        lob_ask_depth_usd=70_000.0,
        price_momentum_bps=-18.0,
    )
    assert sc_diag.phase_regime == "SUPERCRITICAL_DOWN"
    assert sc_diag.net_cascade_edge_bps < 0.0

    # 随后一根剧烈下插针扫空下方全部强平簇 -> 燃料湮灭，转入 EXHAUSTION_LONG_REV 看涨反抽真空态
    field.step_bar_or_tick(
        mark_price=47_200.0,
        high_price=49_850.0,
        low_price=45_500.0,
        open_interest_usd=8_000_000.0,
        taker_cvd_ratio=0.75,
        funding_8h_pct=0.005,
        explicit_long_liq_usd=5_000_000.0,
    )
    exh_diag = field.diagnose(mark_price=47_200.0, lob_bid_depth_usd=120_000.0, lob_ask_depth_usd=120_000.0)
    assert exh_diag.phase_regime == "EXHAUSTION_LONG_REV"
    assert exh_diag.net_cascade_edge_bps > 0.0


def test_jump_diffusion_ou_hysteresis_and_tensor_guard() -> None:
    """验证跳跃扩散 OU 最优停时严格满足 b_exit < b_entry 无抖动滞回性质，且张量路由拦截逆势挡车。"""
    ctrl = JumpDiffusionOUFundingController("SOLUSDT")
    rng = np.random.default_rng(99)
    rates = [0.01 + 0.008 * float(np.sin(i * 0.3)) + float(rng.normal(0.0, 0.002)) for i in range(40)]
    ctrl.observe_series_pct(rates)

    plan_out = ctrl.solve_optimal_control(0.085, roundtrip_cost_bps=7.0, currently_in_position=False)
    assert plan_out.exit_threshold_bps < plan_out.entry_threshold_bps
    assert plan_out.control_action == "ENTER_CARRY"
    assert plan_out.half_life_hours > 0.0

    # 验证 TensorAlphaRouter 在超临界踩踏下跌时强制拦截逆势做多信号
    router = TensorAlphaRouter()
    feat = MultiTimeframeFeatures(
        symbol="BTCUSDT",
        venue_id="binance",
        mark_price=50_000.0,
        min_notional_usd=5.0,
        trend_4h_bias=0.8,
        trend_1h_bias=0.9,
        ker_15m=0.65,
        atr_15m_pct=1.0,
        atr_1h_pct=1.6,
        squeeze_ratio=0.80,
        breakout_z_15m=1.5,
        rsi6_15m=18.0,
        wick_lower_atr=1.5,
        wick_upper_atr=0.2,
        funding_rate_pct=-0.04,
        annualized_funding_pct=-43.8,
        oi_change_pct=2.0,
        taker_cvd_ratio=1.35,
        l2_imbalance=0.35,
        l2_spread_bps=1.5,
        volume_24h_usd=500_000_000.0,
    )
    field = LiquidationCascadeField("BTCUSDT")
    field.seed_equilibrium_open_interest(mark_price=50_000.0, open_interest_usd=45_000_000.0, funding_8h_pct=0.05)
    sc_down = field.diagnose(mark_price=49_800.0, lob_bid_depth_usd=40_000.0, lob_ask_depth_usd=90_000.0, price_momentum_bps=-25.0)
    assert sc_down.phase_regime == "SUPERCRITICAL_DOWN"
    dec = router.route(feat, cascade_diag=sc_down)
    assert dec.signal.action != "LONG"


def test_full_chronos_ablation_7_gates_and_cli_and_telemetry() -> None:
    """核心技术化验收门禁：验证 7/7 硬指标全通过、CLI chronos-bench 零报错及实时遥测契约。"""
    rep = run_chronos_ablation_suite(wal_events=25_000)
    assert rep["ok"] is True
    assert rep["all_gates_passed"] is True, f"Gates failed: {rep['gates']}"
    for gate_name, passed in rep["gates"].items():
        assert passed is True, f"Gate {gate_name} did not pass"

    telem = build_live_chronos_telemetry(
        target_venue="binance",
        ws_ticks_by_venue={"binance": {"ETHUSDT": {"mid": 1660.0, "bid": 1659.9, "ask": 1660.1}}},
        limit=4,
    )
    assert telem["ok"] is True
    assert len(telem["rows"]) == 4
    eth_row = next(r for r in telem["rows"] if r["symbol"] == "ETHUSDT")
    assert abs(eth_row["dislocation_bps"]) < 25.0
    assert abs(sum(telem["global_information_shares"].values()) - 1.0) < 0.01

    rc = cli_main(["chronos-bench", "--json"])
    assert rc == 0
