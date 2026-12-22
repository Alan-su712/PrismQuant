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


@pytest.mark.parametrize("bad_status", ["error", "permission_denied", "network_error", "unconfigured"])
def test_p0_2_unhealthy_rest_status_degrades_safely_without_kill_switch(
    tmp_path: Path, bad_status: str
) -> None:
    """P0-2: REST account_summary 非 ready/ok 状态（哪怕带 positions=[]）必须降级跳过，绝不误判空仓触发 KILL_SWITCH。"""
    kill_p = tmp_path / f"KILL_{bad_status}"
    out = maybe_reconcile_live_positions(
        venue="binance",
        account_summary={"status": bad_status, "positions": []},
        local_positions={"BTCUSDT": {"side": "LONG", "quantity": 0.5}},
        kill_switch_path=kill_p,
        enabled=True,
        kill_on_critical=True,
        now=1000.0,
    )
    assert out is not None
    assert out["degraded"] is True
    assert out["skipped"] is True
    assert out["kill_switch_triggered"] is False
    assert out["critical_drifts"] == 0
    assert not kill_p.exists()


def test_p0_2_exchange_positions_map_accepts_qty_and_alt_perps_emit_quantity() -> None:
    """P0-2: exchange_positions_map 支持 quantity/qty/size/positionAmt；4 个 alt_perps 均同时输出 quantity 与 qty。"""
    import json
    import urllib.parse

    from quant_system.venues.perps.alt_perps import (
        BitgetOmniAdapter,
        GateIOOmniAdapter,
        HyperliquidOmniAdapter,
        KuCoinOmniAdapter,
    )

    mapped = exchange_positions_map(
        {
            "status": "ok",
            "positions": [
                {"symbol": "BTCUSDT", "side": "LONG", "qty": 0.25},
                {"symbol": "ETHUSDT", "side": "SHORT", "quantity": 1.5},
                {"symbol": "SOLUSDT", "side": "LONG", "size": 3.0},
                {"symbol": "XRPUSDT", "positionAmt": "-100"},
            ],
        }
    )
    assert mapped == {
        "BTCUSDT": {"side": "LONG", "quantity": 0.25},
        "ETHUSDT": {"side": "SHORT", "quantity": 1.5},
        "SOLUSDT": {"side": "LONG", "quantity": 3.0},
        "XRPUSDT": {"side": "SHORT", "quantity": 100.0},
    }

    def _bg_tr(_m: str, url: str, _h: dict, _b: bytes | None, _t: float) -> dict:
        p = urllib.parse.urlparse(url).path
        if p == "/api/v2/mix/account/accounts":
            return {"code": "00000", "data": [{"available": "100", "usdtEquity": "120", "unrealizedPL": "5"}]}
        return {
            "code": "00000",
            "data": [{"symbol": "BTCUSDT", "holdSide": "long", "total": "0.2", "openPriceAvg": "60000", "markPrice": "61000"}],
        }

    def _gt_tr(_m: str, url: str, _h: dict, _b: bytes | None, _t: float) -> object:
        p = urllib.parse.urlparse(url).path
        if p == "/api/v4/futures/usdt/accounts":
            return {"total": "100", "unrealised_pnl": "2", "available": "80"}
        if p == "/api/v4/futures/usdt/contracts":
            return [{"name": "ETH_USDT", "quanto_multiplier": "1", "order_price_round": "0.01"}]
        return [{"contract": "ETH_USDT", "size": -4, "entry_price": "3000", "mark_price": "2950"}]

    def _kc_tr(_m: str, url: str, _h: dict, _b: bytes | None, _t: float) -> dict:
        p = urllib.parse.urlparse(url).path
        if p == "/api/v1/account-overview":
            return {"code": "200000", "data": {"accountEquity": "150", "unrealisedPNL": "3", "availableBalance": "120"}}
        if p == "/api/v1/contracts/active":
            return {"code": "200000", "data": [{"symbol": "XBTUSDTM", "multiplier": "1", "tickSize": "0.01"}]}
        return {"code": "200000", "data": [{"symbol": "XBTUSDTM", "currentQty": 2, "avgEntryPrice": "60000", "markPrice": "60500"}]}

    def _hl_tr(_m: str, _u: str, _h: dict, body: bytes | None, _t: float) -> object:
        req = json.loads((body or b"{}").decode("utf-8"))
        if req.get("type") == "clearinghouseState":
            return {
                "marginSummary": {"accountValue": "200", "totalMarginUsed": "20"},
                "withdrawable": "180",
                "assetPositions": [
                    {"position": {"coin": "SOL", "szi": "5.5", "entryPx": "150", "positionValue": "880", "unrealizedPnl": "55"}}
                ],
            }
        return []

    adapters_and_expected = [
        ("bitget", BitgetOmniAdapter(api_key="k", api_secret="s", passphrase="p", transport=_bg_tr), "BTCUSDT", "LONG", 0.2),
        ("gateio", GateIOOmniAdapter(api_key="k", api_secret="s", transport=_gt_tr), "ETHUSDT", "SHORT", 4.0),
        ("kucoin", KuCoinOmniAdapter(api_key="k", api_secret="s", passphrase="p", transport=_kc_tr), "BTCUSDT", "LONG", 2.0),
        ("hyperliquid", HyperliquidOmniAdapter(wallet_address="0x" + "a" * 40, transport=_hl_tr), "SOLUSDT", "LONG", 5.5),
    ]
    for idx, (venue, ad, sym, side, exp_qty) in enumerate(adapters_and_expected):
        acct = ad.account_summary()
        assert acct["status"] == "ok"
        pos = acct["positions"][0]
        assert pos["symbol"] == sym
        assert pos["qty"] == pytest.approx(exp_qty)
        assert pos["quantity"] == pytest.approx(exp_qty)
        rec = maybe_reconcile_live_positions(
            venue=venue,
            account_summary=acct,
            local_positions={sym: {"side": side, "quantity": exp_qty}},
            enabled=True,
            now=2000.0 + idx * 100.0,
        )
        assert rec is not None and rec["in_sync"] is True


def test_p0_2_okx_account_summary_converts_contracts_to_base_quantity_with_lazy_meta() -> None:
    """P0-2: OKX account_summary 懒加载 exchange_info 将合约张数 pos 换算为基础币 quantity，并保留原始 contracts。"""
    import urllib.parse

    from quant_system.venues.perps.okx_perp import OKXOmniAdapter

    calls: list[str] = []

    def _okx_tr(_m: str, url: str, _h: dict, _b: bytes | None, _t: float) -> dict:
        p = urllib.parse.urlparse(url).path
        calls.append(p)
        if p == "/api/v5/account/balance":
            return {"code": "0", "data": [{"totalEq": "1000", "details": [{"availEq": "900"}]}]}
        if p == "/api/v5/account/positions":
            return {
                "code": "0",
                "data": [
                    {
                        "instId": "BTC-USDT-SWAP",
                        "pos": "15",
                        "avgPx": "60000",
                        "markPx": "61000",
                        "liqPx": "50000",
                        "upl": "150",
                        "notionalUsd": "9150",
                        "lever": "5",
                        "mgnMode": "isolated",
                    }
                ],
            }
        if p == "/api/v5/public/instruments":
            return {
                "code": "0",
                "data": [
                    {
                        "instId": "BTC-USDT-SWAP",
                        "state": "live",
                        "tickSz": "0.1",
                        "lotSz": "1",
                        "ctVal": "0.01",
                        "minSz": "1",
                    }
                ],
            }
        return {"code": "0", "data": []}

    okx = OKXOmniAdapter(api_key="k", api_secret="s", passphrase="p", transport=_okx_tr)
    assert okx._meta_cache == {}
    acct = okx.account_summary()
    assert "/api/v5/public/instruments" in calls
    assert acct["status"] == "ready"
    pos = acct["positions"][0]
    assert pos["symbol"] == "BTCUSDT"
    assert pos["contracts"] == pytest.approx(15.0)
    assert pos["quantity"] == pytest.approx(0.15)

    rec = maybe_reconcile_live_positions(
        venue="okx",
        account_summary=acct,
        local_positions={"BTCUSDT": {"side": "LONG", "quantity": 0.15}},
        enabled=True,
        now=3000.0,
    )
    assert rec is not None and rec["in_sync"] is True

