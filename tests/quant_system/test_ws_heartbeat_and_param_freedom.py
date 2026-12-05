"""Phase A 回归测试：全参数自由 Schema 覆盖 + WebSocket 独立心跳线程/Dead-Peer 断链/随机抖动指数退避。"""

from __future__ import annotations

import random
import socket
import threading
import time

from quant_system.prism_core.realtime.ws_stream import (
    CryptoRealtimeFeed,
    compute_reconnect_backoff,
)
from quant_system.runtime_config import (
    DEVELOPER_PARAM_SPECS,
    UserRuntimeConfig,
    collect_param_soft_warnings,
    resolve_param_group,
)


def test_zero_dogma_param_schema_covers_alpha_x_hardware_and_network() -> None:
    groups = {spec["group"] for spec in DEVELOPER_PARAM_SPECS.values()}
    assert {"strategy", "risk", "alpha_x", "hardware", "network"}.issubset(groups)

    cfg = UserRuntimeConfig(
        alpha_x_overrides={
            "half_risk_r": 1.35,
            "breakeven_lock_r": 0.40,
            "partial_tp_r": 2.80,
            "stop_cooldown_seconds": 3600.0,
            "max_tradfi_slots": 2,
            "chop_ker_threshold": 0.15,  # intentionally below soft_min (0.18) to trigger soft warning only
        },
        hardware_overrides={
            "compute_backend": "auto",
            "max_cpu_ratio": 0.80,  # above soft_max (0.70)
            "min_free_vram_mb": 2048,
        },
        network_overrides={
            "ws_ping_interval_s": 12.0,
            "ws_pong_timeout_s": 8.0,
            "ws_jitter_mode": "equal",
        },
        allow_expert_override=True,
    )
    ax = resolve_param_group(cfg, "alpha_x")
    hw = resolve_param_group(cfg, "hardware")
    nw = resolve_param_group(cfg, "network")

    assert ax["half_risk_r"] == 1.35
    assert ax["breakeven_lock_r"] == 0.40
    assert ax["partial_tp_r"] == 2.80
    assert ax["stop_cooldown_seconds"] == 3600.0
    assert ax["max_tradfi_slots"] == 2
    assert ax["chop_ker_threshold"] == 0.15
    assert hw["max_cpu_ratio"] == 0.80
    assert nw["ws_ping_interval_s"] == 12.0
    assert nw["ws_jitter_mode"] == "equal"

    # Soft warnings warn without blocking user autonomy
    warns = collect_param_soft_warnings(cfg)
    warn_keys = {w["key"] for w in warns}
    assert "chop_ker_threshold" in warn_keys
    assert "max_cpu_ratio" in warn_keys

    # Round-trip serialization preserves all custom overrides
    restored = UserRuntimeConfig.from_dict(cfg.to_dict())
    assert restored.alpha_x_overrides == cfg.alpha_x_overrides
    assert restored.hardware_overrides == cfg.hardware_overrides
    assert restored.network_overrides == cfg.network_overrides
    assert restored.allow_expert_override is True


def test_compute_reconnect_backoff_jitter_modes_and_caps() -> None:
    rng = random.Random(42)
    # Deterministic mode
    assert compute_reconnect_backoff(0, base_s=1.0, max_s=30.0, jitter_mode="none") == 1.0
    assert compute_reconnect_backoff(3, base_s=1.0, max_s=30.0, jitter_mode="none") == 8.0
    assert compute_reconnect_backoff(8, base_s=1.0, max_s=30.0, jitter_mode="none") == 30.0

    # Full jitter must spread samples in [0.25*base, min(max, base*2^attempt)]
    samples = [compute_reconnect_backoff(4, base_s=1.0, max_s=30.0, jitter_mode="full", rng=rng) for _ in range(50)]
    assert min(samples) >= 0.25
    assert max(samples) <= 16.0
    assert len(set(samples)) > 20

    # Equal jitter must stay in [exp/2, exp]
    eq_samples = [compute_reconnect_backoff(3, base_s=1.0, max_s=30.0, jitter_mode="equal", rng=rng) for _ in range(50)]
    assert all(4.0 <= s <= 8.0 for s in eq_samples)
    assert len(set(eq_samples)) > 20


def test_independent_heartbeat_thread_detects_dead_peer_and_cuts_socket() -> None:
    """独立 Ping 心跳线程必须在对端静默不回 Pong 时主动 shutdown+close 半开连接。"""
    s_client, s_server = socket.socketpair()
    try:
        feed = CryptoRealtimeFeed(
            "binance",
            ["BTCUSDT"],
            ping_interval_s=0.08,
            pong_timeout_s=0.12,
            jitter_mode="full",
        )
        conn_stop = threading.Event()
        t = threading.Thread(target=feed._heartbeat_loop, args=(s_client, conn_stop), daemon=True)
        t.start()
        t.join(timeout=2.0)

        assert not t.is_alive()
        st = feed.status()
        assert st["dead_peer_cuts"] == 1
        assert "timeout" in st["last_error"].lower()
        # Server side should have received at least one RFC 6455 Ping frame (0x89)
        s_server.settimeout(0.5)
        raw = s_server.recv(64)
        assert len(raw) >= 2 and (raw[0] & 0x0F) == 0x9
    finally:
        for sock in (s_client, s_server):
            try:
                sock.close()
            except OSError:
                pass


def test_independent_heartbeat_stays_alive_when_pong_arrives() -> None:
    """收到正常 Pong 时，心跳线程持续记录 RTT 且绝不误杀健康连接。"""
    s_client, s_server = socket.socketpair()
    try:
        feed = CryptoRealtimeFeed(
            "bybit",
            ["BTCUSDT"],
            ping_interval_s=0.06,
            pong_timeout_s=0.25,
        )
        conn_stop = threading.Event()
        t = threading.Thread(target=feed._heartbeat_loop, args=(s_client, conn_stop), daemon=True)
        t.start()

        s_server.settimeout(1.0)
        raw = s_server.recv(128)
        assert len(raw) > 2
        # Simulate main read loop receiving matching pong
        time.sleep(0.01)
        feed._record_pong()
        time.sleep(0.05)

        st = feed.status()
        assert st["dead_peer_cuts"] == 0
        assert st["ping_rtt_p50_ms"] is not None and st["ping_rtt_p50_ms"] > 0.0
        conn_stop.set()
        t.join(timeout=1.0)
        assert not t.is_alive()
    finally:
        for sock in (s_client, s_server):
            try:
                sock.close()
            except OSError:
                pass


def test_broad_quant_50_dispersed_weights_and_free_slot_bounds() -> None:
    """验证放开 1-200 槽与 1%-100% 单票上限，及 broad_quant_50 单票 <= 3% 机构分散配权。"""
    from datetime import datetime, timedelta, timezone
    from quant_system.data.bars import Bar
    from quant_system.strategy.registry import BROAD_QUANT_50_UNIVERSE, STRATEGY_REGISTRY

    cfg = UserRuntimeConfig(risk_overrides={"max_positions": 50, "max_position_pct": 0.02})
    assert cfg.risk_overrides["max_positions"] == 50
    assert cfg.risk_overrides["max_position_pct"] == 0.02

    spec = STRATEGY_REGISTRY["broad_quant_50"]
    assert len(BROAD_QUANT_50_UNIVERSE) == 50
    assert spec.max_positions == 50
    assert spec.max_position_pct == 0.03
    assert spec.asset_kind == "broad_equities"
    assert "V4.5" not in STRATEGY_REGISTRY["alpha_stock_swing"].label_cn

    # 构造 50 股合成闭合日线，验证 _broad_quant_50_target 严格遵守单票 <= 3% 硬帽
    t0 = datetime(2026, 1, 1, 21, 0, tzinfo=timezone.utc)
    bars: dict[str, list[Bar]] = {}
    for s_idx, sym in enumerate(BROAD_QUANT_50_UNIVERSE):
        seq = []
        px = 100.0 + s_idx * 2.0
        for d in range(80):
            px *= 1.0 + 0.001 * ((d + s_idx) % 5 - 2)
            seq.append(Bar(sym, t0 + timedelta(days=d), px * 0.995, px * 1.01, px * 0.99, px, 1_000_000.0))
        bars[sym] = seq

    weights = spec.target_fn(bars, [])
    assert len(weights) >= 35
    assert max(weights.values()) <= 0.030001
    assert sum(weights.values()) <= 1.0001


def test_settings_service_persists_all_zero_dogma_groups_and_soft_warnings(tmp_path) -> None:
    """验证 Web 设置服务完整持久化 alpha_x / hardware / network 覆盖、返回软警告并支持按组重置。"""
    from quant_system.settings_service import apply_settings_update, build_settings_snapshot

    cfg_path = tmp_path / "user_config.json"
    sec_path = tmp_path / "secrets.json"
    snap0 = build_settings_snapshot(config_path=cfg_path, secrets_path=sec_path)
    assert len(snap0["param_specs"]) >= 56
    assert set(snap0["resolved_param_groups"].keys()) == {"strategy", "risk", "alpha_x", "hardware", "network", "llm"}

    snap1 = apply_settings_update(
        {
            "config": {
                "alpha_x_overrides": {"half_risk_r": 2.4},
                "hardware_overrides": {"max_cpu_ratio": 0.85, "compute_backend": "numpy"},
                "network_overrides": {"ws_ping_interval_s": 5.0, "ws_jitter_mode": "equal"},
            }
        },
        config_path=cfg_path,
        secrets_path=sec_path,
    )
    assert snap1["resolved_param_groups"]["alpha_x"]["half_risk_r"] == 2.4
    assert snap1["resolved_param_groups"]["hardware"]["max_cpu_ratio"] == 0.85
    assert snap1["resolved_param_groups"]["hardware"]["compute_backend"] == "numpy"
    assert snap1["resolved_param_groups"]["network"]["ws_ping_interval_s"] == 5.0
    assert snap1["resolved_param_groups"]["network"]["ws_jitter_mode"] == "equal"
    # 越界值允许保存并产生友善软警告
    assert len(snap1["param_soft_warnings"]) >= 2

    # 按组重置 hardware 不影响 alpha_x / network
    snap2 = apply_settings_update(
        {"reset_param_group": "hardware", "config": {}},
        config_path=cfg_path,
        secrets_path=sec_path,
    )
    assert snap2["resolved_param_groups"]["hardware"]["max_cpu_ratio"] == 0.5
    assert snap2["resolved_param_groups"]["alpha_x"]["half_risk_r"] == 2.4
    assert snap2["resolved_param_groups"]["network"]["ws_ping_interval_s"] == 5.0


