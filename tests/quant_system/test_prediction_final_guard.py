"""仅检验模拟资格、报价预览和最终拒绝原因。全程使用临时账本与布尔替身。"""

from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal

import pytest

from quant_system.prediction import auto_runner, clob_live_executor as live, prediction_ledger
from quant_system.prediction.calibration_engine import official_binary_evidence
from quant_system.prediction.fee_model import buy_from_asks
from tests.quant_system.prediction_evidence import official_evidence


@pytest.fixture
def sample(monkeypatch):
    monkeypatch.setattr(live, "_load_polymarket_private_key_secure", lambda **kw: (True, True, {"sealed": False}))
    monkeypatch.setattr(live, "get_secret", lambda *a, **kw: None)
    monkeypatch.setattr(live, "is_kill_switch_active", lambda *a, **kw: False)
    monkeypatch.setattr(live, "load_slow_lp_state", lambda *a, **kw: {})
    cfg = live.UserRuntimeConfig(prediction_live_enabled=True)
    monkeypatch.setattr(live, "load_runtime_config", lambda *a, **kw: cfg)
    now = datetime.now(timezone.utc)
    state = prediction_ledger._default_pred_ledger(1000., now.isoformat())
    for i in range(100):
        row = official_evidence(i, datetime(2024, 1, 1, tzinfo=timezone.utc) + timedelta(days=i))
        p = .8 + i % 3 * .01
        row.update(calibrated_prob_side=p, mid_market_prob_side=.5, model_brier=round((p-1)**2, 4), market_brier=.25)
        state["settled"].append(row)
    total = round(sum(r["pnl_usd"] for r in state["settled"]), 2)
    state.update(cash_usd=1000+total, equity_usd=1000+total, realized_pnl_usd=total, resolved_count=100)
    return {"stake_usd": 10., "cfg": cfg, "ledger_state": state, "auto_status": {"daily_loss_halted": False}}


@pytest.mark.parametrize("case", ["ready", "no_proof", "off", "provider", "paper", "running", "post_only", "cap", "stop"])
def test_preflight_never_grants_funds_access(sample, monkeypatch, case):
    verdict = live.evaluate_prediction_live_gate(**sample)
    assert verdict["live_unlocked"] and all(c["passed"] for c in verdict["checks"])
    cfg = sample["cfg"]
    expected = "LIVE_EXPOSURE_UNVERIFIED"
    if case == "no_proof":
        sample["current_open_exposure_usd"] = 0.
    if case in {"off", "provider", "paper", "running"}:
        expected = "LIVE_AUTHORIZATION_INVALID"
        cfg.prediction_live_enabled = case != "off"
        cfg.prediction_auto_enabled = case == "paper"
        sample["auto_status"]["running"] = case == "running"
        if case == "provider":
            cfg.prediction_live_provider = "binance_prediction"
    if case == "post_only":
        sample["post_only"] = "false"
        expected = "MARKET_ORDER_FORBIDDEN"
    if case == "cap":
        sample["stake_usd"] = 50.01
        expected = "SINGLE_ORDER_CAP_EXCEEDED"
    if case == "stop":
        monkeypatch.setattr(live, "is_kill_switch_active", lambda *a, **k: True)
        expected = "KILL_SWITCH_ACTIVE"
    guard = live.enforce_prediction_live_order_guard(**sample)
    assert not guard["ok"] and guard["code"] == expected
    if case == "ready":
        assert verdict["preflight_only"] and not verdict["live_exposure_verified"]


@pytest.mark.parametrize("case", ["ok", "loss", "halted", "missing", "broken", "positive", "future", "unknown",
                                  "proxy", "inconsistent", "negative_capital", "unverified_gain", "hinted_loss"])
def test_loss_is_recomputed_before_eligibility(sample, tmp_path, case):
    state = sample["ledger_state"]
    if case in {"loss", "halted", "missing", "broken", "positive", "unverified_gain"}:
        now = datetime.now(timezone.utc)
        for i in range(20):
            row = official_evidence(i + 100, now, won=False)
            row.update(entry_mode="MANUAL_EVENT_CARD", strategy_pillar="MANUAL_EVENT")
            state["settled"].append(row)
        for key in ("cash_usd", "equity_usd", "realized_pnl_usd"):
            state[key] -= 200
        state["updated_utc"] = now.isoformat()
        assert auto_runner.compute_loss_streak_guard(state, now=now)["daily_pnl_usd"] == -200.
        assert state["realized_pnl_usd"] > 0 and sample["cfg"].prediction_daily_loss_cap_pct == 15
        sample["auto_status"].update(daily_loss_halted=case == "halted", daily_pnl_usd=1. if case == "positive" else -200.)
        if case == "unverified_gain":
            state["unrealized_pnl_usd"] = 200.
            state["equity_usd"] += 200.
        if case in {"missing", "broken"}:
            del sample["auto_status"]
            path = sample["status_path"] = tmp_path / "auto.json"
            if case == "broken":
                path.write_text("{", encoding="utf-8")
    if case == "future":
        state["updated_utc"] = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
    if case == "unknown":
        del state["initial_capital_usd"]
    if case == "proxy":
        state["settled"][0]["market_baseline_source"] = "KLINE_PROXY"
    if case == "inconsistent":
        state["realized_pnl_usd"] += 1.
    if case == "negative_capital":
        state["initial_capital_usd"] = -1.
    if case == "hinted_loss":
        sample["auto_status"].update(daily_pnl_usd=-180.)
    verdict = live.evaluate_prediction_live_gate(**sample)
    assert verdict["live_unlocked"] is (case == "ok")
    if case != "proxy":
        assert verdict["checks"][3]["passed"] is (case == "ok")


@pytest.mark.parametrize("status", ["OPEN", "PENDING_OFFICIAL_RESOLUTION", "UNKNOWN", "MISSING", "NEGATIVE"])
def test_unsettled_exposure_is_never_erased(sample, status):
    state = sample["ledger_state"]
    basket = {"cost_usd": 200., "opened_utc": state["updated_utc"], "status": status}
    if status == "MISSING":
        del basket["status"]
    if status == "NEGATIVE":
        basket.update(cost_usd=-1., status="OPEN")
    state["arb_baskets"] = [basket]
    state["cash_usd"] -= 200.
    valid = status in {"OPEN", "PENDING_OFFICIAL_RESOLUTION"}
    assert live._compute_ledger_open_exposure_usd(state) == (200. if valid else None)
    verdict = live.enforce_prediction_live_order_guard(**sample, current_open_exposure_usd=0.,
                                                        max_total_open_exposure_usd=1000.)
    expected = "TOTAL_EXPOSURE_CAP_EXCEEDED" if valid else "NON_FINITE_EXPOSURE"
    assert not verdict["ok"] and verdict["code"] == expected


@pytest.mark.parametrize("fee", [None, 0, 100])
def test_manual_fee_is_only_a_preview(sample, monkeypatch, fee):
    class NoTransport:
        def fetch_clob_fee_rate_bps(self, *args):
            pytest.fail("未核验授权时预览不请求外部费率")

    del sample["cfg"]
    monkeypatch.setattr(live, "build_clob_eip712_order_typed_data", lambda **kw: {})
    preview = live.preview_or_submit_clob_maker_order(
        **sample, token_id="123", best_bid=.48, best_ask=.52, fee_rate_bps=fee, dry_run=True, clob_client=NoTransport(),
    )
    assert preview["ok"] and preview["mode"] == "DRY_RUN_PREVIEW"
    assert preview["fee_rate_verified"] is False


@pytest.mark.parametrize("doc", ["{}", "{", '{"prediction_live_enabled":true,"prediction_auto_enabled":0}',
                                 '{"prediction_live_enabled":true,"prediction_auto_enabled":false,"prediction_live_enabled":false}'])
def test_damaged_prediction_authorization_fails_closed(sample, tmp_path, monkeypatch, doc):
    from quant_system.runtime_config import load_runtime_config

    monkeypatch.setattr(live, "load_runtime_config", load_runtime_config)
    del sample["cfg"]
    path = tmp_path / "config.json"
    path.write_text(doc, encoding="utf-8")
    verdict = live.enforce_prediction_live_order_guard(**sample, runtime_config_path=path)
    assert not verdict["ok"] and verdict["code"] == "LIVE_AUTHORIZATION_INVALID"
    assert path.read_text(encoding="utf-8") == doc


def _priced_receipt(pillar, asks):
    row = official_evidence(1, datetime(2024, 1, 1, tzinfo=timezone.utc), pillar=pillar)
    fill = buy_from_asks(10., asks, .02)
    assert fill and 0 <= fill["slippage_bps"] <= 250
    shares, price, net = fill["shares"], fill["vwap_price"], fill["net_stake_usd"]
    # 按每档真实耗用量独立算一次，不能用均价代替多档费率。
    remain, fee = Decimal(str(shares)), Decimal("0")
    for ask in asks:
        p = Decimal(str(ask["price"]))
        size = min(Decimal(str(ask["size"])), remain)
        fee += (Decimal("0.0625") * size * p * (1 - p)).quantize(Decimal("0.00001"), rounding=ROUND_HALF_UP)
        remain -= size
    assert remain == 0 and fill["fee_usd"] == float(fee)
    mid = round(asks[0]["price"] - .001, 4)
    row.update(shares=shares, net_stake_usd=net, fee_usd=float(fee), execution_price=price, entry_prob=round(price, 4),
               payout_usd=round(shares, 2), pnl_usd=round(round(shares, 2) - 10, 2), fee_rate=float(fee)/net,
               fee_per_share_usd=float(fee)/shares, entry_slippage_bps=fill["slippage_bps"],
               model_brier=.04, calibrated_prob_side=.8, mid_market_prob_side=mid, market_brier=round((1-mid)**2, 4))
    return row


@pytest.mark.parametrize("pillar", ["DERIBIT_SURFACE", "LEGACY_5M"])
@pytest.mark.parametrize("price,count", [(.006, 10), (.01, 2), (.2, 10), (.51, 1), (.51, 10), (.97, 10), (.995, 1)])
def test_valid_costs_across_prices_and_depths(pillar, price, count):
    asks = [{"price": round(price*(1+i*.002), 7), "size": round(.8/price, 4)} for i in range(count-1)]
    asks.append({"price": round(price*(1+(count-1)*.002), 7), "size": 5000.})
    row = _priced_receipt(pillar, asks)
    assert official_binary_evidence(row)


@pytest.mark.parametrize("pillar", ["DERIBIT_SURFACE", "LEGACY_5M"])
@pytest.mark.parametrize("case", ["tiny", "above", "below", "fee_digits", "share_digits", "slippage", "one_tick"])
def test_impossible_costs_never_qualify(pillar, case):
    asks = [{"price": .51, "size": 100.}]
    if case in {"above", "below"}:
        asks.insert(0, {"price": .505, "size": 4.})
    row = _priced_receipt(pillar, asks)
    price, shares, fee = row["execution_price"], row["shares"], row["fee_usd"]
    if case == "slippage":
        row.update(mid_market_prob_side=.49, market_brier=.2601, entry_slippage_bps=251.)
    if case == "share_digits":
        shares -= .00001
    if case in {"tiny", "above", "below", "fee_digits", "one_tick"}:
        fee = {"tiny": .00001, "above": .4, "below": .1, "fee_digits": fee-.000001, "one_tick": fee-.00001}[case]
        shares = int((9.98-fee) / price * 10000) / 10000
    net = price * shares
    assert 0 <= 9.98-fee-net < .00011
    row.update(fee_usd=fee, shares=shares, net_stake_usd=net, payout_usd=round(shares, 2),
               pnl_usd=round(round(shares, 2) - 10, 2), fee_rate=fee/net, fee_per_share_usd=fee/shares)
    assert not official_binary_evidence(row)
