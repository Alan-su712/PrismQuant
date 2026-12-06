"""私有 User-Data 流快照接入周期对账的单元测试（纯 mock，无网络）。"""

from __future__ import annotations

from typing import Any

import pytest

from quant_system.prism_core.alpha_x import live_reconcile as lr


class FakeStream:
    def __init__(self, *, fresh: bool, positions: dict[str, Any]) -> None:
        self._fresh = fresh
        self._positions = positions

    def is_fresh(self, max_age_s: float = 60.0) -> bool:
        return self._fresh

    def positions_snapshot(self) -> dict[str, Any]:
        return self._positions


def _run(**kwargs: Any) -> dict[str, Any] | None:
    lr.reset_reconcile_throttle()
    params: dict[str, Any] = {
        "venue": "binance",
        "account_summary": {"positions": []},
        "local_positions": {},
        "enabled": True,
        "interval_seconds": 5.0,
        "now": 1_700_000_000.0,
        "private_ws": True,
        "api_key": "k",
        "api_secret": "s",
    }
    params.update(kwargs)
    return lr.maybe_reconcile_live_positions(**params)


def test_fresh_private_ws_snapshot_is_preferred(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeStream(fresh=True, positions={"BTCUSDT": {"side": "LONG", "quantity": 2.0}})
    monkeypatch.setattr(lr, "_get_private_stream", lambda v, k, s: fake)
    report = _run()
    assert report is not None
    assert report["exchange_source"] == "private_ws"
    assert report["private_ws_fresh"] is True
    # REST 说空仓、WS 说有多单 → 必须有漂移
    assert int(report["total_drifts"]) >= 1


def test_stale_private_ws_snapshot_falls_back_to_rest(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeStream(fresh=False, positions={"BTCUSDT": {"side": "LONG", "quantity": 2.0}})
    monkeypatch.setattr(lr, "_get_private_stream", lambda v, k, s: fake)
    report = _run(
        account_summary={"positions": [{"symbol": "BTCUSDT", "quantity": 1.0, "side": "LONG"}]},
        local_positions={"BTCUSDT": {"side": "LONG", "quantity": 1.0}},
    )
    assert report is not None
    assert report["exchange_source"] == "rest"
    assert report["private_ws_fresh"] is False
    assert report["in_sync"] is True


def test_missing_stream_falls_back_to_rest(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lr, "_get_private_stream", lambda v, k, s: None)
    report = _run(account_summary={"positions": [{"symbol": "BTCUSDT", "quantity": 1.0, "side": "LONG"}]})
    assert report is not None
    assert report["exchange_source"] == "rest"
    assert report["private_ws_fresh"] is False


def test_private_ws_not_requested_never_creates_stream(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, str, str]] = []

    def fail(v: str, k: str, s: str) -> None:
        calls.append((v, k, s))
        return None

    monkeypatch.setattr(lr, "_get_private_stream", fail)
    report = _run(private_ws=False, account_summary={"positions": [{"symbol": "BTCUSDT", "quantity": 1.0, "side": "LONG"}]})
    assert report is not None
    assert report["exchange_source"] == "rest"
    assert calls == []


def test_ws_snapshot_conflict_is_reported_against_local(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeStream(fresh=True, positions={"BTCUSDT": {"side": "LONG", "quantity": 2.0}})
    monkeypatch.setattr(lr, "_get_private_stream", lambda v, k, s: fake)
    report = _run(
        local_positions={"BTCUSDT": {"side": "LONG", "quantity": 2.0}},
    )
    assert report is not None
    assert report["exchange_source"] == "private_ws"
    assert report["in_sync"] is True


def test_reset_private_streams_stops_cached_streams(monkeypatch: pytest.MonkeyPatch) -> None:
    stopped: list[bool] = []

    class Stoppable(FakeStream):
        def stop(self, timeout: float = 2.0) -> None:
            stopped.append(True)

    fake = Stoppable(fresh=True, positions={})
    with lr._PRIVATE_LOCK:  # noqa: SLF001 - 测试清理路径
        lr._PRIVATE_STREAMS.clear()
        lr._PRIVATE_STREAMS["BINANCE"] = fake  # type: ignore[assignment]
    lr.reset_private_streams()
    assert stopped == [True]
    with lr._PRIVATE_LOCK:  # noqa: SLF001
        assert lr._PRIVATE_STREAMS == {}
