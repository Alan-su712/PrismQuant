"""Phase IX Lane 3 安全回归测试：risk_gates 有限校验与零洗白、唯一实盘闸口、币安 WAL 冻结、CLOB EIP-712 加固与 V2 看板路由。"""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from tests.quant_system.prediction_evidence import official_evidence
from quant_system.broker.base import BrokerError
from quant_system.dashboard.routes_prediction_lab import PREDICTION_LAB_POST_PATHS
from quant_system.dashboard.routes_security import handle_security_post
from quant_system.dashboard.server import create_server
from quant_system.prediction.binance_prediction_client import BinancePredictionClient
from quant_system.prediction.clob_live_executor import (
    HARD_SINGLE_ORDER_CAP_USD,
    SIGNATURE_TYPE_EOA,
    SIGNATURE_TYPE_GNOSIS_SAFE,
    SIGNATURE_TYPE_POLY_PROXY,
    ZERO_ADDRESS,
    build_clob_eip712_order_typed_data,
    enforce_prediction_live_order_guard,
    evaluate_prediction_live_gate,
    preview_or_submit_clob_maker_order,
)
from quant_system.prediction.l2_tick_recorder import record_barrier_l2_snapshots
from quant_system.prediction.polymarket_client import PolymarketClient, simulate_clob_fill
from quant_system.prediction.prediction_ledger import PredictionPaperLedger
from quant_system.prediction.risk_gates import (
    audit_rule_and_oracle_risk,
    evaluate_risk_free_hurdle,
    simulate_atomic_basket_fill,
)
from quant_system.runtime_config import UserRuntimeConfig, save_runtime_config
from quant_system.secrets_store import get_vault_for_secrets_path


# ---------------------------------------------------------------------------
# 1. risk_gates.py: math.isfinite() 全量 Fail-Closed + 霸王条款零洗白 + 真实吃档深度
# ---------------------------------------------------------------------------


def test_risk_gates_non_finite_fail_closed_and_no_clause_whitewash() -> None:
    # 1) holding_days=NaN 绝不再放大 365 倍穿透，所有 NaN/Inf/非法值均 Fail-Closed
    for bad_kwargs in (
        {"net_profit_usd": 5.0, "capital_locked_usd": 100.0, "holding_days": float("nan")},
        {"net_profit_usd": 5.0, "capital_locked_usd": 100.0, "holding_days": float("inf")},
        {"net_profit_usd": 5.0, "capital_locked_usd": 100.0, "holding_days": 0.0},
        {"net_profit_usd": 5.0, "capital_locked_usd": 100.0, "holding_days": -10.0},
        {"net_profit_usd": float("nan"), "capital_locked_usd": 100.0, "holding_days": 10.0},
        {"net_profit_usd": float("inf"), "capital_locked_usd": 100.0, "holding_days": 10.0},
        {"net_profit_usd": 5.0, "capital_locked_usd": float("nan"), "holding_days": 10.0},
        {"net_profit_usd": 5.0, "capital_locked_usd": 100.0, "holding_days": 10.0, "risk_free_apy_pct": float("nan")},
        {"net_profit_usd": 5.0, "capital_locked_usd": 100.0, "holding_days": 10.0, "safety_margin_pct": float("inf")},
    ):
        res = evaluate_risk_free_hurdle(**bad_kwargs)
        assert res["passed"] is False, f"非有限或非法入参必须拦截: {bad_kwargs}"

    # 2) simulate_atomic_basket_fill 对 NaN/Inf 全面 Fail-Closed
    good_leg = {"market_id": "a", "side": "YES", "ask_price": 0.45, "depth_usd": 500.0, "book_source": "CLOB_L2"}
    assert simulate_atomic_basket_fill([good_leg], bundle_units=float("nan"))["passed"] is False
    assert simulate_atomic_basket_fill([good_leg], bundle_units=float("inf"))["passed"] is False
    assert simulate_atomic_basket_fill([good_leg], bundle_units=10.0, max_leg_slippage_bps=float("nan"))["passed"] is False
    assert simulate_atomic_basket_fill(
        [{"market_id": "a", "side": "YES", "ask_price": float("nan"), "depth_usd": 500.0, "book_source": "CLOB_L2"}],
        bundle_units=10.0,
    )["passed"] is False
    assert simulate_atomic_basket_fill(
        [{"market_id": "a", "side": "YES", "ask_price": 0.45, "depth_usd": float("nan"), "book_source": "CLOB_L2"}],
        bundle_units=10.0,
    )["passed"] is False
    assert simulate_atomic_basket_fill(
        [{"market_id": "a", "side": "YES", "ask_price": 0.45, "depth_usd": 500.0, "slippage_bps": float("nan"), "book_source": "CLOB_L2"}],
        bundle_units=10.0,
    )["passed"] is False
    assert simulate_atomic_basket_fill(
        [
            {
                "market_id": "a",
                "side": "YES",
                "ask_price": 0.45,
                "asks": [{"price": float("nan"), "size": 200.0}],
                "book_source": "CLOB_L2",
            }
        ],
        bundle_units=10.0,
    )["passed"] is False

    # 3) 霸王条款零洗白：即便规则文本含 "Binance" / "Chainlink" 等客观词，命中主观/裁量短语一律 HIGH/False
    for clause_text in (
        "Settled via Binance spot price, or at its discretion by the committee.",
        "Chainlink BTC/USD feed is referenced, subject to sole discretion of market creators.",
        "Official Binance 1m close unless subjective review determines otherwise.",
    ):
        audit = audit_rule_and_oracle_risk({
            "question": "Will BTC hit $120k on Binance?",
            "resolutionSource": "Binance",
            "rules": clause_text,
        })
        assert audit["tier"] == "HIGH", f"客观词不得洗白霸王条款: {clause_text}"
        assert audit["passed"] is False
        assert audit["matched_high_risk"]


def test_simulate_atomic_basket_fill_checks_post_sweep_cost_not_top_ask() -> None:
    # 场景 A（有 asks 档位）：卖一 0.40 仅 10 份，卖二 0.80 有 35 份（总计仅 45 份 < 目标 50 份）
    # 旧逻辑用 50 * 0.40 = $20 预算去模拟，会在 0.40 花 $4 + 0.80 花 $16 = $20 误判 depth_ok=True！
    # 新逻辑必须按真实 50 份吃档，发现总份额不足 50 份直接拒绝！
    thin_book_leg = {
        "market_id": "thin_leg",
        "side": "YES",
        "ask_price": 0.40,
        "asks": [
            {"price": 0.40, "size": 10.0},
            {"price": 0.80, "size": 35.0},
        ],
        "book_source": "CLOB_L2",
    }
    res_thin = simulate_atomic_basket_fill([thin_book_leg], bundle_units=50.0, max_leg_slippage_bps=10_000.0)
    assert res_thin["passed"] is False
    assert res_thin["failed_reason"] == "INSUFFICIENT_LEVEL_DEPTH"

    # 场景 B（无 asks 仅有汇总 depth_usd + slippage_bps）：
    # 卖一价 0.50 * 100 份 = $50，按卖一价 * 1.10 仅需 $55；
    # 加上 500bps 滑点后实际吃档成本 = $52.50，真实需求 $52.50 * 1.10 = $57.75 > 可用 $56.0 -> 必须拦截！
    slip_leg = {
        "market_id": "slip_leg",
        "side": "YES",
        "ask_price": 0.50,
        "depth_usd": 56.0,
        "slippage_bps": 500.0,
        "book_source": "CLOB_L2",
    }
    res_slip = simulate_atomic_basket_fill([slip_leg], bundle_units=100.0, max_leg_slippage_bps=600.0)
    assert res_slip["passed"] is False
    assert res_slip["failed_reason"] == "INSUFFICIENT_LEG_DEPTH"

    # 顺带验证 simulate_clob_fill 对 NaN 拦截
    assert simulate_clob_fill({"asks": [{"price": 0.5, "size": 100}]}, side="BUY", stake_usd=float("nan"))["ok"] is False


# ---------------------------------------------------------------------------
# 2. 唯一不可绕过实盘安全闸口 & routes_security.py $50 硬上限
# ---------------------------------------------------------------------------


def _make_unlocked_gate_fixtures(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, max_stake: float = 50.0) -> tuple[Path, Path, dict[str, Any]]:
    cfg_p = tmp_path / "user_config.json"
    sec_p = tmp_path / "secrets.json"
    cfg = UserRuntimeConfig()
    cfg.prediction_max_stake_usd = max_stake
    save_runtime_config(cfg, cfg_p)

    monkeypatch.setattr("quant_system.prediction.clob_live_executor.is_kill_switch_active", lambda *_a, **_kw: False)
    monkeypatch.setattr("quant_system.prediction.clob_live_executor.get_secret", lambda name, **_kw: "0x" + "22" * 32 if "polymarket" in name else "bn_secret_val")

    class _FakeUnsealedVault:
        def is_enrolled(self) -> bool:
            return True

        def status(self) -> dict[str, Any]:
            return {"sealed": False, "emergency_locked": False, "masked_keys": {}}

    monkeypatch.setattr("quant_system.prediction.clob_live_executor.get_vault_for_secrets_path", lambda _p=None: _FakeUnsealedVault())
    start = datetime(2024, 1, 1, tzinfo=timezone.utc)
    settled_100 = [
        {"model_brier": 0.1089 if i % 2 else 0.1296, "market_brier": 0.2209, "pnl_usd": 4.0,
         "calibrated_prob_side": 0.67 if i % 2 else 0.64, "mid_market_prob_side": 0.53,
         **official_evidence(i, start + timedelta(days=i), price=.54)}
        for i in range(100)
    ]
    ledger = {
        "settled": settled_100,
        "venue": "polymarket_paper",
        "updated_utc": settled_100[-1]["settled_utc"],
        "initial_capital_usd": 1000.0,
        "unrealized_pnl_usd": 0.0,
        "positions": [],
        "arb_baskets": [],
        "brier_score": 0.12,
        "market_baseline_brier": 0.22,
        "realized_pnl_usd": round(sum(r["pnl_usd"] for r in settled_100), 2),
    }
    return cfg_p, sec_p, ledger


def test_hard_cap_and_no_advisory_bypass_in_live_gate_and_guard(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert HARD_SINGLE_ORDER_CAP_USD == 50.0
    cfg_p, sec_p, ledger = _make_unlocked_gate_fixtures(tmp_path, monkeypatch, max_stake=50.0)

    # 1) 所有 5 项门禁均已取消 advisory=True 误导标
    gate_ok = evaluate_prediction_live_gate(
        ledger_state=ledger,
        auto_status={"daily_loss_halted": False},
        runtime_config_path=cfg_p,
        secrets_path=sec_p,
        stake_usd=20.0,
        post_only=True,
    )
    assert gate_ok["live_unlocked"] is True
    assert all(c["advisory"] is False for c in gate_ok["checks"])

    # 2) 用户配置 prediction_max_stake_usd = 100.0 (> HARD_SINGLE_ORDER_CAP_USD) 必须导致门禁 5 失败
    cfg_over = UserRuntimeConfig()
    cfg_over.prediction_max_stake_usd = 100.0
    gate_over = evaluate_prediction_live_gate(
        ledger_state=ledger,
        auto_status={"daily_loss_halted": False},
        cfg=cfg_over,
        secrets_path=sec_p,
        stake_usd=10.0,
        post_only=True,
    )
    assert gate_over["live_unlocked"] is False
    c5 = next(c for c in gate_over["checks"] if c["id"] == "maker_order_cap")
    assert c5["passed"] is False

    # 3) enforce_prediction_live_order_guard 覆盖全部拦截维度
    g_disabled = enforce_prediction_live_order_guard(
        stake_usd=25.0,
        order_type="LIMIT",
        post_only=True,
        provider="polymarket",
        ledger_state=ledger,
        auto_status={"daily_loss_halted": False},
        runtime_config_path=cfg_p,
        secrets_path=sec_p,
    )
    # 模拟资格通过不能代替主动开启预测实盘。
    assert not g_disabled["ok"] and g_disabled["code"] == "LIVE_AUTHORIZATION_INVALID"

    # MARKET 禁单
    g_mkt = enforce_prediction_live_order_guard(
        stake_usd=25.0,
        order_type="MARKET",
        post_only=True,
        ledger_state=ledger,
        auto_status={"daily_loss_halted": False},
        runtime_config_path=cfg_p,
        secrets_path=sec_p,
    )
    assert g_mkt["ok"] is False and g_mkt["code"] == "MARKET_ORDER_FORBIDDEN"

    # NaN / 超 $50 硬顶禁单
    assert enforce_prediction_live_order_guard(stake_usd=float("nan"), runtime_config_path=cfg_p, secrets_path=sec_p)["code"] == "NON_FINITE_ORDER_PARAM"
    assert enforce_prediction_live_order_guard(stake_usd=50.01, runtime_config_path=cfg_p, secrets_path=sec_p)["code"] == "SINGLE_ORDER_CAP_EXCEEDED"

    # 总在途敞口超限拦截（已有 $180 + 新单 $30 > $200）
    ledger_heavy = dict(ledger, positions=[{"market_id": "p1", "stake_usd": 180.0, "opened_utc": ledger["updated_utc"]}])
    g_exp = enforce_prediction_live_order_guard(
        stake_usd=30.0,
        order_type="LIMIT",
        post_only=True,
        max_total_open_exposure_usd=200.0,
        ledger_state=ledger_heavy,
        auto_status={"daily_loss_halted": False},
        runtime_config_path=cfg_p,
        secrets_path=sec_p,
    )
    assert g_exp["ok"] is False and g_exp["code"] == "TOTAL_EXPOSURE_CAP_EXCEEDED"

    # KILL_SWITCH 激活立即拦截
    monkeypatch.setattr("quant_system.prediction.clob_live_executor.is_kill_switch_active", lambda *_a, **_kw: True)
    g_kill = enforce_prediction_live_order_guard(
        stake_usd=10.0,
        order_type="LIMIT",
        post_only=True,
        ledger_state=ledger,
        auto_status={"daily_loss_halted": False},
        runtime_config_path=cfg_p,
        secrets_path=sec_p,
    )
    assert g_kill["ok"] is False and g_kill["code"] == "KILL_SWITCH_ACTIVE"


def test_routes_security_rejects_prediction_max_stake_over_50(tmp_path: Path) -> None:
    import types

    cfg_p = tmp_path / "user_config.json"
    sec_p = tmp_path / "secrets.json"
    save_runtime_config(UserRuntimeConfig(), cfg_p)
    captured: list[tuple[int, dict[str, Any]]] = []

    class _DummyHandler:
        def _send_json(self, payload: dict[str, Any], status: int = 200) -> None:
            captured.append((status, payload))

    srv = types.SimpleNamespace(
        runtime_config_path=cfg_p,
        secrets_path=sec_p,
        security_vault=get_vault_for_secrets_path(sec_p),
        security_audit=types.SimpleNamespace(record=lambda *a, **k: None),
        kill_switch_path=tmp_path / "KILL_SWITCH",
    )
    for bad_cap in (50.01, 200, 0.5, float("nan"), float("inf")):
        captured.clear()
        handled = handle_security_post(
            _DummyHandler(),
            srv,
            "/api/prediction/live-mode",
            {
                "mode": "live",
                "live_manual_read": True,
                "acknowledge_risk": True,
                "confirm_phrase": "CONFIRM LIVE",
                "prediction_max_stake_usd": bad_cap,
            },
        )
        assert handled is True
        assert captured[-1][0] == 400
        assert captured[-1][1]["ok"] is False


# ---------------------------------------------------------------------------
# 3. binance_prediction_client.py 封死零风控直通 + WAL + RECONCILING 冻结态
# ---------------------------------------------------------------------------


def test_binance_prediction_client_guard_market_ban_and_reconciling_freeze(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg_p, sec_p, ledger = _make_unlocked_gate_fixtures(tmp_path, monkeypatch, max_stake=50.0)
    wal_p = tmp_path / "bn_pred_wal.json"
    tx_calls: list[str] = []
    mode_flag = {"behavior": "timeout"}

    def fake_transport(method: str, url: str, headers: dict[str, str], body: bytes | None, timeout: float) -> bytes:
        if "/api/v3/time" in url:
            return json.dumps({"serverTime": 1_700_000_000_000}).encode("utf-8")
        tx_calls.append(url)
        if mode_flag["behavior"] == "timeout":
            raise BrokerError("network", "HTTP 502 Bad Gateway while placing order bundle")
        return json.dumps({"data": {"orderId": "bn-ord-1", "status": "ACCEPTED"}}).encode("utf-8")

    client = BinancePredictionClient(
        api_key="bn_key_test",
        api_secret="bn_secret_test",
        transport=fake_transport,
        wal_path=wal_p,
        secrets_path=sec_p,
        runtime_config_path=cfg_p,
    )

    # 1) get_quote 与 place_order_bundle 均严禁 MARKET 市价单（0 网络请求）
    q_mkt = client.get_quote(market_id="m1", outcome_id="o1", amount_usd=10.0, order_type="MARKET")
    assert q_mkt["ok"] is False and q_mkt["code"] == "MARKET_ORDER_FORBIDDEN"
    p_mkt = client.place_order_bundle(quote_id="q1", wallet_address="0x1234567890abcdef1234567890abcdef12345678", order_type="MARKET", stake_usd=10.0, dry_run=False)
    assert p_mkt["ok"] is False and p_mkt["code"] == "MARKET_ORDER_FORBIDDEN"
    assert len(tx_calls) == 0

    # 2) 未通过实盘门禁时（样本为 0）立即被统一闸口拦截，0 网络请求
    blocked = client.place_order_bundle(
        quote_id="q1",
        wallet_address="0x1234567890abcdef1234567890abcdef12345678",
        order_type="LIMIT",
        stake_usd=15.0,
        dry_run=False,
        ledger_state={"settled": [], "realized_pnl_usd": 0.0},
        auto_status={"daily_loss_halted": False},
    )
    assert blocked["ok"] is False and blocked["code"] == "LIVE_GATE_BLOCKED"
    assert len(tx_calls) == 0

    # 其他平台的官方结果不能用于币安准入。
    cross_venue = client.place_order_bundle(
        quote_id="different-venue", wallet_address="0x1234567890abcdef1234567890abcdef12345678",
        order_type="LIMIT", stake_usd=15.0, dry_run=False, ledger_state=ledger, auto_status={},
    )
    assert cross_venue["code"] == "LIVE_GATE_BLOCKED" and not tx_calls

    # 3) 仅在下列内存传输专项隔离资金守卫，独立验证超时、预写日志和冻结状态。
    monkeypatch.setattr("quant_system.prediction.clob_live_executor.enforce_prediction_live_order_guard",
                        lambda **kw: {"ok": True, "provider": "binance_prediction"})
    res_502 = client.place_order_bundle(
        quote_id="q-502",
        wallet_address="0x1234567890abcdef1234567890abcdef12345678",
        order_type="LIMIT",
        stake_usd=15.0,
        dry_run=False,
        ledger_state=ledger,
        auto_status={"daily_loss_halted": False},
    )
    assert res_502["ok"] is False
    assert res_502["code"] == "RECONCILING_FROZEN"
    assert res_502["status"] == "RECONCILING"
    cid = res_502["client_order_id"]
    assert cid.startswith("pqbn_")
    assert len(tx_calls) == 1

    wal_st = client.get_wal_status()
    assert wal_st["reconciling_frozen"] is True
    assert wal_st["intents"][cid]["status"] == "RECONCILING"

    # 4) 冻结态下任何新单必须被立即阻断，绝不再发网络请求！
    mode_flag["behavior"] = "ok"
    res_follow = client.place_order_bundle(
        quote_id="q-next",
        wallet_address="0x1234567890abcdef1234567890abcdef12345678",
        order_type="LIMIT",
        stake_usd=10.0,
        dry_run=False,
        ledger_state=ledger,
        auto_status={"daily_loss_halted": False},
    )
    assert res_follow["ok"] is False
    assert res_follow["code"] == "RECONCILING_FROZEN"
    assert len(tx_calls) == 1

    # 5) 人工对账解除冻结后，新单恢复放行并成功落盘 SUBMITTED
    client.clear_reconciling_state(cid, resolution="CONFIRMED_NOT_FILLED")
    res_ok = client.place_order_bundle(
        quote_id="q-next",
        wallet_address="0x1234567890abcdef1234567890abcdef12345678",
        order_type="LIMIT",
        stake_usd=10.0,
        dry_run=False,
        ledger_state=ledger,
        auto_status={"daily_loss_halted": False},
    )
    assert res_ok["ok"] is True
    assert len(tx_calls) == 2
    assert client.get_wal_status()["intents"][res_ok["client_order_id"]]["status"] == "SUBMITTED"


# ---------------------------------------------------------------------------
# 4. Polymarket CLOB 私钥、EIP-712 精度/费率/签名类型与实时盘口护栏
# ---------------------------------------------------------------------------


def test_polymarket_private_key_isolation_and_no_env_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sec_p = tmp_path / "secrets.json"
    monkeypatch.setenv("POLYMARKET_PRIVATE_KEY", "0x" + "ab" * 32)

    # 1) 禁止向 PolymarketClient 传入明文私钥常驻实例内存
    with pytest.raises(ValueError):
        PolymarketClient(private_key="0x" + "ab" * 32)

    # 2) from_runtime 不常驻 _private_key，且默认禁用未启用 Vault 时的明文环境变量回退
    cli_default = PolymarketClient.from_runtime(secrets_path=sec_p)
    assert not hasattr(cli_default, "_private_key")
    assert cli_default.has_live_credentials() is False

    # 3) evaluate_prediction_live_gate 默认同样禁止静默回退明文环境变量
    cfg_p = tmp_path / "cfg.json"
    save_runtime_config(UserRuntimeConfig(), cfg_p)
    gate_no_env = evaluate_prediction_live_gate(
        ledger_state={"settled": [], "realized_pnl_usd": 0.0},
        auto_status={"daily_loss_halted": False},
        runtime_config_path=cfg_p,
        secrets_path=sec_p,
    )
    assert gate_no_env["has_polymarket_key"] is False

    # 4) 仅在显式 allow_env_key_for_test=True 时允许测试使用环境变量
    cli_test = PolymarketClient.from_runtime(secrets_path=sec_p, allow_env_key_for_test=True)
    assert cli_test.has_live_credentials() is True
    assert not hasattr(cli_test, "_private_key")


def test_eip712_maker_validation_fee_rate_signature_type_and_tick_quantization() -> None:
    valid_maker = "0x1111111111111111111111111111111111111111"
    valid_signer = "0x2222222222222222222222222222222222222222"

    # 1) 非法 maker_address / 零地址立即抛 ValueError，绝不静默降级 ZERO_ADDRESS
    for bad_addr in ("", "not-an-address", "0x1234", "0x" + "g" * 40, ZERO_ADDRESS):
        with pytest.raises(ValueError):
            build_clob_eip712_order_typed_data(
                token_id="999",
                side="BUY",
                limit_price=0.50,
                stake_usd=10.0,
                maker_address=bad_addr,
            )

    # 2) 非法 signature_type 抛 ValueError；0/1/2 正确写入 typed_data
    with pytest.raises(ValueError):
        build_clob_eip712_order_typed_data(
            token_id="999",
            limit_price=0.50,
            stake_usd=10.0,
            maker_address=valid_maker,
            signature_type=3,
        )

    class _MockFeeClient:
        def fetch_clob_fee_rate_bps(self, token_id: str) -> int:
            assert token_id == "tok-fee-1"
            return 1000

    for sig_t in (SIGNATURE_TYPE_EOA, SIGNATURE_TYPE_POLY_PROXY, SIGNATURE_TYPE_GNOSIS_SAFE):
        eip = build_clob_eip712_order_typed_data(
            token_id="tok-fee-1",
            side="BUY",
            limit_price=0.4837,
            stake_usd=15.0,
            maker_address=valid_maker,
            signer_address=valid_signer,
            signature_type=sig_t,
            tick_size=0.001,
            clob_client=_MockFeeClient(),
        )
        msg = eip["typed_data"]["message"]
        assert msg["signatureType"] == sig_t
        assert msg["feeRateBps"] == "1000"
        assert msg["maker"] == valid_maker
        assert msg["signer"] == valid_signer
        # tick_size=0.001 下 BUY 向下量化为 0.483，且 makerAmount / takerAmount 精确等于 0.483
        assert eip["summary"]["limit_price"] == 0.483
        assert Decimal(msg["makerAmount"]) / Decimal(msg["takerAmount"]) == Decimal("0.483")
        assert int(msg["makerAmount"]) <= 15_000_000


def test_preview_or_submit_removes_fake_book_and_enforces_freshness_depth_deviation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg_p, sec_p, ledger = _make_unlocked_gate_fixtures(tmp_path, monkeypatch, max_stake=50.0)
    now_t = 1_750_000_000.0

    # 1) 不传盘口时绝不再默认 0.49/0.51，直接拦截
    no_bk = preview_or_submit_clob_maker_order(
        token_id="t1",
        stake_usd=10.0,
        dry_run=True,
        runtime_config_path=cfg_p,
        secrets_path=sec_p,
    )
    assert no_bk["ok"] is False and no_bk["code"] == "MISSING_OR_INVALID_ORDER_BOOK"

    # 2) 盘口超 5s 新鲜度立即拦截 STALE_ORDER_BOOK
    stale = preview_or_submit_clob_maker_order(
        token_id="t1",
        best_bid=0.48,
        best_ask=0.52,
        book_fetched_at_ts=now_t - 8.0,
        book_depth_usd=200.0,
        now_ts=now_t,
        stake_usd=10.0,
        dry_run=True,
        runtime_config_path=cfg_p,
        secrets_path=sec_p,
    )
    assert stale["ok"] is False and stale["code"] == "STALE_ORDER_BOOK"

    # 3) 实盘模式深度不足拦截 INSUFFICIENT_BOOK_DEPTH
    thin = preview_or_submit_clob_maker_order(
        token_id="t1",
        best_bid=0.48,
        best_ask=0.52,
        book_fetched_at_ts=now_t - 1.0,
        book_depth_usd=5.0,
        now_ts=now_t,
        stake_usd=20.0,
        dry_run=False,
        ledger_state=ledger,
        auto_status={"daily_loss_halted": False},
        runtime_config_path=cfg_p,
        secrets_path=sec_p,
    )
    assert thin["ok"] is False and thin["code"] == "INSUFFICIENT_BOOK_DEPTH"

    # 4) 偏离护栏超限拦截 PRICE_DEVIATION_EXCEEDED
    dev = preview_or_submit_clob_maker_order(
        token_id="t1",
        best_bid=0.48,
        best_ask=0.52,
        book_fetched_at_ts=now_t - 1.0,
        book_depth_usd=500.0,
        reference_price=0.75,
        max_price_deviation_bps=500.0,
        now_ts=now_t,
        stake_usd=10.0,
        dry_run=True,
        runtime_config_path=cfg_p,
        secrets_path=sec_p,
    )
    assert dev["ok"] is False and dev["code"] == "PRICE_DEVIATION_EXCEEDED"

    # 5) 实盘模式无法获取 fee_rate_bps 时禁止硬编码 0 签名
    class _BrokenFeeClient:
        def fetch_clob_fee_rate_bps(self, token_id: str) -> None:
            return None

    no_fee = preview_or_submit_clob_maker_order(
        token_id="t1",
        best_bid=0.48,
        best_ask=0.52,
        book_fetched_at_ts=now_t - 1.0,
        book_depth_usd=500.0,
        now_ts=now_t,
        stake_usd=10.0,
        dry_run=False,
        clob_client=_BrokenFeeClient(),
        ledger_state=ledger,
        auto_status={"daily_loss_halted": False},
        runtime_config_path=cfg_p,
        secrets_path=sec_p,
    )
    assert no_fee["ok"] is False and no_fee["code"] == "FEE_RATE_UNAVAILABLE"
    assert no_fee["guard_code"] == "LIVE_AUTHORIZATION_INVALID" and not no_fee["fee_rate_verified"]


# ---------------------------------------------------------------------------
# 5. routes_prediction_lab.py: overview 透出 V2 元数据与 L2 统计 + archive-v2 CSRF 保护
# ---------------------------------------------------------------------------


def test_dashboard_overview_v2_meta_barrier_l2_and_archive_v2_csrf(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import quant_system.dashboard.server as srv_mod
    import quant_system.prediction.l2_tick_recorder as l2_mod
    import quant_system.prediction.prediction_ledger as ledger_mod

    assert "/api/prediction/ledger/archive-v2" in PREDICTION_LAB_POST_PATHS

    cfg_p = tmp_path / "user_config.json"
    sec_p = tmp_path / "secrets.json"
    ledger_p = tmp_path / "prediction_paper_ledger.json"
    scan_p = tmp_path / "prediction_scan.json"
    l2_dir = tmp_path / "l2_snapshots"
    save_runtime_config(UserRuntimeConfig(prediction_paper_capital_usd=1000.0), cfg_p)

    monkeypatch.setattr(srv_mod, "PREDICTION_PAPER_LEDGER_PATH", ledger_p)
    monkeypatch.setattr(srv_mod, "PREDICTION_SCAN_PATH", scan_p)
    monkeypatch.setattr(ledger_mod, "PREDICTION_PAPER_LEDGER_PATH", ledger_p)
    monkeypatch.setattr(l2_mod, "PREDICTION_L2_SNAPSHOTS_DIR", l2_dir)

    # 先写入一条障碍 5 档 L2 快照 + 制造一笔旧账本记录与残留 .tmp
    record_barrier_l2_snapshots(
        [
            {
                "market_id": "mk-btc-100k",
                "asset": "BTC",
                "strike_usd": 100000.0,
                "payoff_type": "ONE_TOUCH",
                "bids": [{"price": 0.44, "size": 100.0}],
                "asks": [{"price": 0.46, "size": 120.0}],
                "spot_price": 95000.0,
            }
        ],
        base_dir=l2_dir,
        now_utc=datetime(2026, 6, 15, 12, 0, tzinfo=timezone.utc),
    )
    lg = PredictionPaperLedger(ledger_path=ledger_p, initial_capital=1000.0)
    lg.place_paper_bet(
        market_id="mk-old-v1",
        question="BTC > 100k?",
        side="YES",
        entry_prob=0.50,
        calibrated_prob_side=0.65,
        stake_usd=20.0,
    )
    stale_tmp = tmp_path / ".prediction_paper_ledger-orphan.tmp"
    stale_tmp.write_text("{}", encoding="utf-8")

    server = create_server("127.0.0.1", 0, runtime_config_path=cfg_p, secrets_path=sec_p)
    th = threading.Thread(target=server.serve_forever, daemon=True)
    th.start()
    try:
        base = f"http://127.0.0.1:{server.server_port}"

        # 1) 缺 CSRF 或非法 Origin 调 POST /api/prediction/ledger/archive-v2 必须 403
        for bad_hdr in (
            {"Content-Type": "application/json", "Origin": base},
            {"Content-Type": "application/json", "Origin": "https://evil.example", "X-PrismQuant-Token": server.csrf_token},
        ):
            req_bad = urllib.request.Request(
                f"{base}/api/prediction/ledger/archive-v2",
                data=b'{"initial_capital_usd": 1500}',
                headers=bad_hdr,
                method="POST",
            )
            with pytest.raises(urllib.error.HTTPError) as exc_info:
                urllib.request.urlopen(req_bad, timeout=5)
            assert exc_info.value.code == 403

        # 2) 合法 Origin + CSRF 执行归档并启动纯净 V2 账本
        hdr = {"Content-Type": "application/json", "Origin": base, "X-PrismQuant-Token": server.csrf_token}
        req_ok = urllib.request.Request(
            f"{base}/api/prediction/ledger/archive-v2",
            data=json.dumps({"initial_capital_usd": 1500.0, "reason": "v2_deribit_clean"}).encode("utf-8"),
            headers=hdr,
            method="POST",
        )
        with urllib.request.urlopen(req_ok, timeout=10) as resp:
            arch = json.loads(resp.read().decode("utf-8"))
        assert arch["ok"] is True
        assert arch["schema_version"] == 2
        assert arch["cohort"] == "v2_deribit_clean"
        assert Path(arch["archive_path"]).is_file()
        assert not stale_tmp.exists()

        # 3) GET /api/prediction/overview 透出 V2 账本元数据与障碍 5 档 L2 统计
        with urllib.request.urlopen(f"{base}/api/prediction/overview", timeout=10) as resp:
            ov = json.loads(resp.read().decode("utf-8"))
        assert ov["ok"] is True
        assert ov["schema_version"] == 2
        assert ov["cohort"] == "v2_deribit_clean"
        assert ov["ledger_meta"]["schema_version"] == 2
        assert ov["ledger_meta"]["cohort"] == "v2_deribit_clean"
        assert ov["barrier_l2_stats"]["files_count"] >= 1
        assert ov["barrier_l2_stats"]["total_bytes"] > 0
        assert ov["barrier_l2_stats"]["recent_records_count"] >= 1
    finally:
        server.shutdown()
        server.server_close()
