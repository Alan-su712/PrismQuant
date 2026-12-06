"""Alpha-X 实盘周期对账接线测试（纯逻辑，无网络）。"""

from __future__ import annotations

from pathlib import Path

import pytest

from quant_system.prism_core.alpha_x.live_reconcile import (
    exchange_positions_map,
    local_positions_map,
    maybe_reconcile_live_positions,
    reset_reconcile_throttle,
)


@pytest.fixture(autouse=True)
def _clear_throttle() -> None:
    reset_reconcile_throttle()
    yield
    reset_reconcile_throttle()


def _acct(*rows: dict) -> dict:
    return {"status": "ready", "positions": list(rows)}


def test_disabled_returns_none() -> None:
    out = maybe_reconcile_live_positions(
        venue="binance",
        account_summary=_acct(),
        local_positions={},
        enabled=False,
    )
    assert out is None


def test_in_sync_matching_positions() -> None:
    out = maybe_reconcile_live_positions(
        venue="binance",
        account_summary=_acct({"symbol": "BTCUSDT", "side": "LONG", "quantity": 0.5}),
        local_positions={"BTCUSDT": {"side": "LONG", "quantity": 0.5}},
        enabled=True,
        now=1000.0,
    )
    assert out is not None
    assert out["in_sync"] is True
    assert out["critical_drifts"] == 0
    assert out["venue"] == "BINANCE"
    assert out["checked_at_utc"].endswith("Z")


def test_ghost_and_orphan_detected() -> None:
    out = maybe_reconcile_live_positions(
        venue="binance",
        account_summary=_acct({"symbol": "ETHUSDT", "side": "SHORT", "quantity": 2.0}),
        local_positions={"BTCUSDT": {"side": "LONG", "quantity": 1.0}},
        enabled=True,
        now=1000.0,
    )
    assert out is not None
    assert out["in_sync"] is False
    assert out["critical_drifts"] == 2
    kinds = {d["drift_type"] for d in out["drifts"]}
    assert kinds == {"GHOST_LOCAL_POSITION", "ORPHAN_EXCHANGE_POSITION"}


def test_side_mismatch_detected() -> None:
    out = maybe_reconcile_live_positions(
        venue="bybit",
        account_summary=_acct({"symbol": "BTCUSDT", "side": "SHORT", "quantity": 1.0}),
        local_positions={"BTCUSDT": {"side": "LONG", "quantity": 1.0}},
        enabled=True,
        now=1000.0,
    )
    assert out is not None
    assert [d["drift_type"] for d in out["drifts"]] == ["SIDE_MISMATCH"]
    assert out["critical_drifts"] == 1


def test_qty_drift_warning_then_critical() -> None:
    warn = maybe_reconcile_live_positions(
        venue="okx",
        account_summary=_acct({"symbol": "BTCUSDT", "side": "LONG", "quantity": 1.10}),
        local_positions={"BTCUSDT": {"side": "LONG", "quantity": 1.0}},
        enabled=True,
        now=1000.0,
    )
    assert warn is not None
    assert [d["severity"] for d in warn["drifts"]] == ["WARNING"]

    reset_reconcile_throttle()
    crit = maybe_reconcile_live_positions(
        venue="okx",
        account_summary=_acct({"symbol": "BTCUSDT", "side": "LONG", "quantity": 1.5}),
        local_positions={"BTCUSDT": {"side": "LONG", "quantity": 1.0}},
        enabled=True,
        now=2000.0,
    )
    assert crit is not None
    assert [d["severity"] for d in crit["drifts"]] == ["CRITICAL"]


def test_kill_switch_triggered_on_critical(tmp_path: Path) -> None:
    kill_p = tmp_path / "KILL_SWITCH"
    out = maybe_reconcile_live_positions(
        venue="binance",
        account_summary=_acct(),
        local_positions={"BTCUSDT": {"side": "LONG", "quantity": 1.0}},
        kill_switch_path=kill_p,
        enabled=True,
        kill_on_critical=True,
        now=1000.0,
    )
    assert out is not None
    assert out["kill_switch_triggered"] is True
    assert kill_p.exists()


def test_kill_switch_not_triggered_when_disabled_eq(tmp_path: Path) -> None:
    kill_p = tmp_path / "KILL_SWITCH"
    out = maybe_reconcile_live_positions(
        venue="binance",
        account_summary=_acct(),
        local_positions={"BTCUSDT": {"side": "LONG", "quantity": 1.0}},
        kill_switch_path=kill_p,
        enabled=True,
        kill_on_critical=False,
        now=1000.0,
    )
    assert out is not None
    assert out["kill_switch_triggered"] is False
    assert not kill_p.exists()


def test_throttle_skips_within_interval() -> None:
    kwargs = dict(
        venue="binance",
        account_summary=_acct(),
        local_positions={},
        enabled=True,
        interval_seconds=30.0,
    )
    first = maybe_reconcile_live_positions(**kwargs, now=1000.0)
    assert first is not None
    assert maybe_reconcile_live_positions(**kwargs, now=1010.0) is None
    assert maybe_reconcile_live_positions(**kwargs, now=1031.0) is not None


def test_reset_throttle_allows_immediate_rerun() -> None:
    kwargs = dict(venue="binance", account_summary=_acct(), local_positions={}, enabled=True, interval_seconds=60.0)
    assert maybe_reconcile_live_positions(**kwargs, now=1000.0) is not None
    assert maybe_reconcile_live_positions(**kwargs, now=1001.0) is None
    reset_reconcile_throttle()
    assert maybe_reconcile_live_positions(**kwargs, now=1002.0) is not None


def test_local_positions_map_filters_flat_and_invalid() -> None:
    state = {
        "positions": {
            "btcusdt": {"side": "LONG", "quantity": 0.5},
            "ETHUSDT": {"side": "SHORT", "quantity": 0},
            "BAD": "not-a-mapping",
            "": {"side": "LONG", "quantity": 1},
        }
    }
    out = local_positions_map(state)
    assert out == {"BTCUSDT": {"side": "LONG", "quantity": 0.5}}


def test_exchange_positions_map_derives_side_from_position_amt() -> None:
    acct = _acct(
        {"symbol": "BTCUSDT", "positionAmt": -2.0},
        {"symbol": "ETHUSDT", "size": "1.5", "side": "long"},
        {"symbol": "XRPUSDT", "quantity": 0},
    )
    out = exchange_positions_map(acct)
    assert out["BTCUSDT"] == {"side": "SHORT", "quantity": 2.0}
    assert out["ETHUSDT"] == {"side": "LONG", "quantity": 1.5}
    assert "XRPUSDT" not in out


def test_account_summary_missing_positions_is_empty() -> None:
    assert exchange_positions_map({"status": "ready"}) == {}
    assert exchange_positions_map(None) == {}


def test_runtime_config_reconcile_defaults_and_roundtrip() -> None:
    from quant_system.runtime_config import UserRuntimeConfig

    cfg = UserRuntimeConfig()
    assert cfg.crypto_reconcile_enabled is False
    assert cfg.crypto_reconcile_interval_seconds == 30.0
    assert cfg.crypto_reconcile_kill_on_critical is True

    data = cfg.to_dict()
    assert data["crypto_reconcile_enabled"] is False

    custom = UserRuntimeConfig.from_dict(
        {
            "crypto_reconcile_enabled": True,
            "crypto_reconcile_interval_seconds": 5.0,
            "crypto_reconcile_kill_on_critical": False,
        }
    )
    assert custom.crypto_reconcile_enabled is True
    assert custom.crypto_reconcile_interval_seconds == 5.0
    assert custom.crypto_reconcile_kill_on_critical is False
    # 下限夹取：不允许 0 或负数导致每周期都打交易所
    clamped = UserRuntimeConfig.from_dict({"crypto_reconcile_interval_seconds": 0})
    assert clamped.crypto_reconcile_interval_seconds == 5.0
