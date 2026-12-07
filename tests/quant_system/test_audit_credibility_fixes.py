"""Phase 1 可信度修复（P0 公信力地雷清零 + P1 数学与风控正确性修复）专项 PoC 回归测试。"""

from __future__ import annotations

import hashlib
import json
import math
import threading
import tomllib
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import numpy as np
import pytest

import prismquant
import quant_system
from quant_system.backtest.alpha_stock_swing_backtest import simulate_alpha_backtest
from quant_system.calendar import ET
from quant_system.crypto_derivs.futures_risk_guard import FuturesRiskGuard
from quant_system.dashboard.server import create_server
from quant_system.data.bars import Bar
from quant_system.experimental.rough_signature import estimate_rough_hurst
from quant_system.prediction.combinatorial_arb import scan_monotonicity_arbs
from quant_system.prism_core.alpha_x.execution_fsm import (
    MAKER_FEE_RATE,
    TAKER_FEE_RATE,
    ConvexityExecutionFSM,
)
from quant_system.prism_core.exchanges.bybit_adapter import BybitOmniAdapter
from quant_system.security.audit_chain import TamperEvidentAuditChain
from quant_system.settings_service import VERSION_DISPLAY
from quant_system.strategy.alpha_stock_swing import AlphaParams
from quant_system.tradfi_kernel.ast_engine import (
    PanelTensorContext,
    _op_pit_gate,
    compile_expression,
)
from quant_system.venues.base import BrokerError


def test_version_unity_across_pyproject_and_packages() -> None:
    """P0-5: pyproject.toml、quant_system、prismquant 与显示版本号必须严格统一为 0.11.0rc1。"""
    root = Path(__file__).resolve().parents[2]
    pyproject = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    assert pyproject["project"]["version"] == "0.11.0rc1"
    assert quant_system.__version__ == "0.11.0rc1"
    assert prismquant.__version__ == "0.11.0rc1"
    assert prismquant.__version_display__ == "v0.11.0rc1"
    assert VERSION_DISPLAY == "v0.11.0rc1"


def test_pit_gate_rejects_zero_lag_and_accepts_positive_lag() -> None:
    """P0-1: PitGate(x, 0) 必须在编译期与算子期双层报错，PitGate(x, 1) 严格滞后 1 bar。"""
    with pytest.raises(ValueError):
        compile_expression("PitGate($close, 0)")

    arr = np.array([[10.0], [20.0], [30.0], [40.0]], dtype=np.float64)
    with pytest.raises(ValueError, match="lag_bars >= 1"):
        _op_pit_gate(arr, 0)

    expr = compile_expression("PitGate($close, 1)")
    ctx = PanelTensorContext(
        fields={"close": arr},
        timestamps=("2024-01-02", "2024-01-03", "2024-01-04", "2024-01-05"),
        symbols=("AAPL",),
    )
    out = expr.evaluate(ctx)
    assert np.isnan(out[0, 0])
    assert out[1, 0] == pytest.approx(10.0)
    assert out[2, 0] == pytest.approx(20.0)
    assert out[3, 0] == pytest.approx(30.0)


def test_audit_chain_detects_tail_truncation_clear_delete_and_v1_downgrade(tmp_path: Path) -> None:
    """P0-2: 复现删尾行、清空文件、删除文件、无 HMAC 的 v1 降级覆写 4 类攻击，均须返回 valid=False。"""
    log_path = tmp_path / "security_audit_chain.jsonl"
    hmac_key = b"test-host-hmac-secret-key-32bytes"
    chain = TamperEvidentAuditChain(path=log_path, hmac_key=hmac_key)

    chain.record("VAULT_ENROLLED", "INFO", {"slot": "password"})
    chain.record("LIVE_UNLOCKED", "WARN", {"venue": "binance"})
    chain.record("KILL_SWITCH_ACTIVATED", "CRITICAL", {"reason": "drill"})

    ok_res = chain.verify_chain()
    assert ok_res["valid"] is True
    assert ok_res["entries_checked"] == 3

    orig_lines = log_path.read_text(encoding="utf-8").splitlines()
    assert len(orig_lines) == 3

    # 攻击 1：删除最后一行（截尾攻击）
    log_path.write_text("\n".join(orig_lines[:2]) + "\n", encoding="utf-8")
    trunc_res = chain.verify_chain()
    assert trunc_res["valid"] is False

    # 攻击 2：清空整个审计日志文件
    log_path.write_text("", encoding="utf-8")
    clear_res = chain.verify_chain()
    assert clear_res["valid"] is False

    # 攻击 3：直接删除审计日志文件（保留独立水线文件）
    log_path.unlink()
    del_res = chain.verify_chain()
    assert del_res["valid"] is False

    # 攻击 4：用结构合法但剥离 entry_hmac 的 v1 记录整文件重写（含相同行数 seq=3）
    prev = "0" * 64
    forged_lines: list[str] = []
    for seq in (1, 2, 3):
        rec: dict[str, Any] = {
            "seq": seq,
            "ts_utc": f"2026-12-01T00:00:0{seq}+00:00",
            "event": "FORGED_BENIGN_EVENT",
            "severity": "INFO",
            "details": {"forged": True},
            "prev_hash": prev,
        }
        canonical = json.dumps(rec, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        rec["entry_hash"] = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        prev = rec["entry_hash"]
        forged_lines.append(json.dumps(rec, ensure_ascii=False))
    log_path.write_text("\n".join(forged_lines) + "\n", encoding="utf-8")

    downgrade_res = chain.verify_chain()
    assert downgrade_res["valid"] is False


def test_bybit_uta_fallback_honestly_reports_account_margin(monkeypatch: pytest.MonkeyPatch) -> None:
    """P0-3: Bybit UTA 账户存在其他仓位而无法切全仓/逐仓时，必须诚实回报 UTA_ACCOUNT_MARGIN。"""
    adapter = BybitOmniAdapter(api_key="k", api_secret="s")

    def fake_signed_request(method: str, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        if path == "/v5/position/switch-isolated":
            raise BrokerError("rejected", "100028: Unified account cannot switch isolated per symbol")
        if path == "/v5/position/list":
            return {"list": [{"symbol": "ETHUSDT", "size": "1.5"}]}
        if path == "/v5/position/set-leverage":
            return {}
        return {}

    monkeypatch.setattr(adapter, "_signed_request", fake_signed_request)
    res = adapter.ensure_isolated_and_leverage("BTCUSDT", 5)
    assert res["marginType"] == "UTA_ACCOUNT_MARGIN"
    assert res["marginType"] != "ISOLATED"
    assert res["uta_fallback"] == "existing_positions_preserved"
    assert res["leverage"] == 5


def test_audit_verify_endpoint_invokes_tls_tofu_sentinel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P0-2: POST /api/security/audit-verify 传 check_tls=true 时必须真实调用 TOFU 哨兵巡检。"""
    srv = create_server(
        host="127.0.0.1",
        port=0,
        status_path=tmp_path / "status.json",
        paper_ledger_path=tmp_path / "paper_ledger.json",
        kill_switch_path=tmp_path / "KILL_SWITCH",
        runtime_config_path=tmp_path / "user_config.json",
        secrets_path=tmp_path / "secrets.dpapi",
        logs_dir=tmp_path / "logs",
    )
    called_hosts: list[tuple[str, int]] = []

    def fake_inspect_tls(host: str, port: int = 443, timeout: float = 4.0) -> dict[str, Any]:
        called_hosts.append((host, port))
        return {
            "host": host,
            "port": port,
            "ok": True,
            "tls_version": "TLSv1.3",
            "pin_status": "PIN_MATCHED",
            "sha256_fingerprint": "aa" * 32,
        }

    monkeypatch.setattr(srv.host_sentinel, "inspect_tls_endpoint", fake_inspect_tls)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    port = srv.server_port
    base = f"http://127.0.0.1:{port}"
    try:
        req = urllib.request.Request(
            base + "/api/security/audit-verify",
            data=json.dumps({"check_tls": True, "tls_hosts": ["api.binance.com"]}).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Origin": base,
                "X-PrismQuant-Token": srv.csrf_token,
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            assert resp.status == 200
            payload = json.loads(resp.read().decode("utf-8"))
        assert payload["ok"] is True
        assert called_hosts == [("api.binance.com", 443)]
        assert len(payload["tls_endpoints"]) == 1
        assert payload["tls_endpoints"][0]["pin_status"] == "PIN_MATCHED"
    finally:
        srv.shutdown()
        srv.server_close()


def test_combinatorial_arb_blocks_cross_type_barrier_vs_expiry_false_arb() -> None:
    """P1-1: 盘中触及 $120k 与到期收盘高于 $100k 不存在逻辑蕴含，禁止报出假无风险套利。"""
    end_iso = "2026-12-31T23:59:59Z"

    # 场景 A：跨类型（hit 120k vs close above 100k），故意倒挂成本 0.40 + 0.42 = 0.82（旧版会报 ~21% 假套利）
    mixed_events = [
        {
            "id": "ev-mixed",
            "title": "Bitcoin December 2026 Markets",
            "slug": "btc-dec-2026",
            "closed": False,
            "markets": [
                {
                    "id": "m-hit-120k",
                    "question": "Will Bitcoin hit $120,000 by December 31, 2026?",
                    "endDate": end_iso,
                    "outcomePrices": ["0.60", "0.40"],
                    "clobTokenIds": ["tok-a-yes", "tok-a-no"],
                    "liquidityNum": 50_000,
                    "volumeNum": 100_000,
                    "active": True,
                    "closed": False,
                },
                {
                    "id": "m-close-100k",
                    "question": "Will Bitcoin close above $100,000 on December 31, 2026?",
                    "endDate": end_iso,
                    "outcomePrices": ["0.42", "0.58"],
                    "clobTokenIds": ["tok-b-yes", "tok-b-no"],
                    "liquidityNum": 50_000,
                    "volumeNum": 100_000,
                    "active": True,
                    "closed": False,
                },
            ],
        }
    ]
    assert scan_monotonicity_arbs(mixed_events, target_stake_usd=100.0) == []

    # 场景 B：同为盘中触及（hit 120k => hit 100k），严格逻辑蕴含成立，真实倒挂必须检出
    same_kind_events = [
        {
            "id": "ev-same",
            "title": "Bitcoin December 2026 Touch Markets",
            "slug": "btc-touch-dec-2026",
            "closed": False,
            "markets": [
                {
                    "id": "m-hit-120k",
                    "question": "Will Bitcoin hit $120,000 by December 31, 2026?",
                    "endDate": end_iso,
                    "outcomePrices": ["0.60", "0.40"],
                    "clobTokenIds": ["tok-a-yes", "tok-a-no"],
                    "liquidityNum": 50_000,
                    "volumeNum": 100_000,
                    "active": True,
                    "closed": False,
                },
                {
                    "id": "m-hit-100k",
                    "question": "Will Bitcoin hit $100,000 by December 31, 2026?",
                    "endDate": end_iso,
                    "outcomePrices": ["0.42", "0.58"],
                    "clobTokenIds": ["tok-b-yes", "tok-b-no"],
                    "liquidityNum": 50_000,
                    "volumeNum": 100_000,
                    "active": True,
                    "closed": False,
                },
            ],
        }
    ]
    arbs = scan_monotonicity_arbs(same_kind_events, target_stake_usd=100.0)
    assert len(arbs) == 1
    assert arbs[0]["arb_type"] == "STRIKE_MONOTONICITY"


def _synth_rough_vol_returns(n: int, hurst: float, seed: int) -> np.ndarray:
    """生成真实 Gatheral-Jaisson-Rosenbaum 粗糙波动率收益序列 r_t = sigma_0 * exp(B_t^H) * eps_t。"""
    idx = np.arange(1, n + 1, dtype=np.float64)
    cov = 0.5 * (
        np.power(idx[:, None], 2.0 * hurst)
        + np.power(idx[None, :], 2.0 * hurst)
        - np.power(np.abs(idx[:, None] - idx[None, :]), 2.0 * hurst)
    )
    chol = np.linalg.cholesky(cov + 1e-12 * np.eye(n))
    rng = np.random.default_rng(seed)
    scale = 0.55 / (3.0 ** hurst)
    lv = (chol @ rng.standard_normal(n)) * scale
    lv = lv - float(np.mean(lv))
    return 0.015 * np.exp(lv) * rng.standard_normal(n)


def test_estimate_rough_hurst_distinguishes_rough_brownian_and_persistent_fbm() -> None:
    """P1-4: 粗糙波动率 Hurst 估计器必须在 GJR 合成波动率过程上清晰恢复 H=0.10/0.50/0.85，告别旧版 ~0.41 常数失真。"""
    h_rough = float(np.mean([estimate_rough_hurst(_synth_rough_vol_returns(600, 0.10, seed=s))[0] for s in range(10)]))
    h_bm = float(np.mean([estimate_rough_hurst(_synth_rough_vol_returns(600, 0.50, seed=s + 50))[0] for s in range(10)]))
    h_pers = float(np.mean([estimate_rough_hurst(_synth_rough_vol_returns(600, 0.85, seed=s + 100))[0] for s in range(10)]))

    assert h_rough < 0.25, f"粗糙波动率 H=0.10 估计失真: {h_rough}"
    assert 0.38 < h_bm < 0.68, f"布朗波动率 H=0.50 估计失真: {h_bm}"
    assert h_pers > 0.72, f"持续波动率 H=0.85 估计失真: {h_pers}"
    assert h_rough < h_bm < h_pers
    assert (h_pers - h_rough) > 0.50


def _make_trend_bars(
    symbol: str,
    n_days: int,
    *,
    start: date,
    daily_growth: float,
    base_price: float = 100.0,
    wiggle: float = 0.0,
) -> list[Bar]:
    out: list[Bar] = []
    px = base_price
    cur = start
    added = 0
    while added < n_days:
        if cur.weekday() < 5:
            # 周期性呼吸回踩避免单调拉升导致 RSI(5) == 100 被追高过滤器屏蔽
            step_ret = daily_growth + (wiggle * math.sin(added * 1.15))
            o = px
            c = px * (1.0 + step_ret)
            h = max(o, c) * 1.006
            l = min(o, c) * 0.994
            ts = datetime(cur.year, cur.month, cur.day, 16, 0, tzinfo=ET).astimezone(timezone.utc)
            out.append(Bar(symbol=symbol, timestamp=ts, open=o, high=h, low=l, close=c, volume=5_000_000.0))
            px = c
            added += 1
        cur += timedelta(days=1)
    return out


def test_alpha_backtest_liquidates_delisted_holding_and_frees_slot() -> None:
    """P1-2: DS2/Alpha 回测遇到持仓股停牌或收购退市（连续缺失 >= 5 交易日）时必须强平清算并释放槽位。"""
    start = date(2022, 1, 3)
    qqq = _make_trend_bars("QQQ", 140, start=start, daily_growth=0.0018, base_price=300.0, wiggle=0.004)
    # 领涨股在第 95 个交易日后突然停止报价（模拟退市/收购退市）
    delisted_full = _make_trend_bars("DELISTX", 95, start=start, daily_growth=0.0045, base_price=50.0, wiggle=0.012)
    # 另一只慢一点的正常存活股票，供退市释放槽位后验证现金与交易流畅
    survivor = _make_trend_bars("ALIVE", 140, start=start, daily_growth=0.0028, base_price=80.0, wiggle=0.010)

    eval_start_day = qqq[70].timestamp.astimezone(ET).date()
    res = simulate_alpha_backtest(
        {"QQQ": qqq, "DELISTX": delisted_full, "ALIVE": survivor},
        params=AlphaParams(max_positions=1),
        universe=("DELISTX", "ALIVE"),
        start_date=eval_start_day,
        cost_bps=10.0,
    )
    assert res["exit_counts"].get("DELISTED_LIQUIDATION", 0) >= 1
    assert res["n_trades"] >= 1
    assert math.isfinite(res["final_usd"]) and res["final_usd"] > 0.0


def test_alpha_x_partial_tp_charges_taker_fee(tmp_path: Path) -> None:
    """P1-3a: Alpha-X 40% 市价部分止盈减仓必须按 TAKER_FEE_RATE 计费，不再错记为 MAKER_FEE_RATE。"""
    fsm = ConvexityExecutionFSM(
        "binance",
        state_path=tmp_path / "alpha_x_state.json",
        attribution_path=tmp_path / "alpha_x_attr.json",
        initial_capital_usd=10_000.0,
    )
    entry_px = 100.0
    qty = 10.0
    r_unit = 5.0
    fsm.state["positions"]["BTCUSDT"] = {
        "symbol": "BTCUSDT",
        "side": "LONG",
        "quantity": qty,
        "entry_price": entry_px,
        "mark_price": entry_px,
        "r_unit_price": r_unit,
        "server_stop_price": entry_px - r_unit,
        "take_profit_price": entry_px + 6.0 * r_unit,
        "liquidation_price": entry_px * 0.5,
        "leverage": 2,
        "isolated_margin_usd": 500.0,
        "breakeven_armed": True,
        "partial_tp_taken": False,
        "mfe_r": 0.0,
        "mae_r": 0.0,
        "regime": "TREND",
        "opened_utc": "2026-12-01T00:00:00+00:00",
    }
    # 价格涨到 112.0 => cur_r = (112 - 100) / 5 = 2.4R >= 2.2R，触发 40% (4.0 qty) 部分减仓
    target_px = 112.0
    events = fsm.update_positions(marks={"BTCUSDT": target_px}, atr_pcts={"BTCUSDT": 1.5})
    assert any(ev.get("event") == "PARTIAL_TP_40PCT" for ev in events)

    expected_taker_fee = round(4.0 * target_px * TAKER_FEE_RATE, 4)
    wrong_maker_fee = round(4.0 * target_px * MAKER_FEE_RATE, 4)
    assert fsm.state["fees_paid_usd"] == pytest.approx(expected_taker_fee, abs=1e-3)
    assert fsm.state["fees_paid_usd"] != pytest.approx(wrong_maker_fee, abs=1e-3)


def test_futures_risk_guard_blocks_unsafe_leverage_entry(tmp_path: Path) -> None:
    """P1-3b: FuturesRiskGuard 在全仓请求、宽止损强平缓冲不足或单日回撤触发 5% 熔断时必须明确拦截开仓。"""
    guard = FuturesRiskGuard()
    ks_path = tmp_path / "NO_KILL"

    # 1. 严禁全仓 CROSS 模式
    cross_blocked = guard.evaluate_entry(
        symbol="BTCUSDT",
        side="LONG",
        entry_price=100_000.0,
        stop_price=98_000.0,
        requested_leverage=3,
        margin_mode="CROSS",
        equity_usd=1_000.0,
        available_balance_usd=1_000.0,
        kill_switch_path=ks_path,
    )
    assert cross_blocked.approved is False
    assert "ISOLATED_MARGIN_LOCK" in cross_blocked.triggered_locks

    # 2. 触发 5% 单日回撤红线熔断
    dd_blocked = guard.evaluate_entry(
        symbol="BTCUSDT",
        side="LONG",
        entry_price=100_000.0,
        stop_price=99_000.0,
        requested_leverage=2,
        margin_mode="ISOLATED",
        equity_usd=1_000.0,
        available_balance_usd=1_000.0,
        daily_pnl_usd=-60.0,
        funding_rate_pct=0.01,
        kill_switch_path=ks_path,
    )
    assert dd_blocked.approved is False
    assert "DAILY_DRAWDOWN_5PCT_CIRCUIT" in dd_blocked.triggered_locks

    # 3. 合法逐仓带止损开仓必须放行（并验证与 crypto_runner 调用签名一致）
    ok_res = guard.evaluate_entry(
        symbol="BTCUSDT",
        side="LONG",
        entry_price=100_000.0,
        stop_price=98_500.0,
        requested_leverage=3,
        margin_mode="ISOLATED",
        equity_usd=1_000.0,
        available_balance_usd=1_000.0,
        daily_pnl_usd=0.0,
        funding_rate_pct=0.01,
        max_risk_per_trade_pct=1.5,
        allow_high_leverage_sandbox=False,
        is_tradfi_perp=False,
        conviction=75.0,
        kill_switch_path=ks_path,
    )
    assert ok_res.approved is True
    assert ok_res.buffer_ratio >= 2.2


def test_vault_permanent_unseal_persists_across_restart_and_never_locks_after_24h(tmp_path: Path) -> None:
    """图7恶性Bug回归：选「永久保持解封（本机硬件锁）」后跨重启、超 24h / 30d 均不回锁；手动封存或急停立刻清零。"""
    from quant_system.security.sovereign_vault import (
        SovereignVault,
        generate_recovery_key,
    )
    from quant_system.security.totp_qr import compute_totp, generate_totp_secret

    vault_path = tmp_path / "perm-vault.pqv"
    v1 = SovereignVault(vault_path=vault_path)
    totp_sec = generate_totp_secret()
    rk = generate_recovery_key()
    t0 = 1_760_000_000.0

    # 1. 初始化默认 24h，随后通过 switch_session_policy 一键切为「永久保持解封（本机硬件锁）」
    v1.enroll(
        master_password="StrongPassword2026!",
        security_qa=[("Q1", "Ans1"), ("Q2", "Ans2")],
        totp_secret_b32=totp_sec,
        totp_code=compute_totp(totp_sec, timestamp=t0),
        recovery_key=rk,
        initial_live_secrets={"binance_api_key": "bn-key-perm-001"},
        ttl_seconds=86_400,
        now=t0,
    )
    sw = v1.switch_session_policy(persist_permanent=True, ttl_seconds=0, now=t0 + 10.0)
    assert sw["ok"] is True
    assert sw["persist_permanent"] is True
    assert sw["never_expire"] is True
    assert vault_path.with_suffix(".session").exists()

    # 2. 模拟看板重启（全新实例）且时间推进 45 天（远超原 24h 上限）——必须自动恢复且不回锁！
    v2 = SovereignVault(vault_path=vault_path)
    t_45d = t0 + 45 * 86_400.0
    st2 = v2.status(now=t_45d)
    assert st2["enrolled"] is True
    assert st2["sealed"] is False
    assert st2["never_expire"] is True
    assert st2["persist_permanent"] is True
    assert st2["memory_only"] is False
    assert v2.get_live_secret("binance_api_key", now=t_45d) == "bn-key-perm-001"

    # 3. 手动封存后必须立即销毁永久票据，新实例进入封存态
    v2.seal_and_zeroize(emergency=False, reason="manual_seal")
    assert not vault_path.with_suffix(".session").exists()
    v3 = SovereignVault(vault_path=vault_path)
    assert v3.status(now=t_45d + 5.0)["sealed"] is True

    # 4. 通过 unseal(persist_permanent=True) 再次永久解封，跨重启 100 天仍保持解封
    t_re = t_45d + 60.0
    u_res = v3.unseal(
        totp_code=compute_totp(totp_sec, timestamp=t_re),
        auth_method="password",
        master_password="StrongPassword2026!",
        ttl_seconds=0,
        persist_permanent=True,
        now=t_re,
    )
    assert u_res["persist_permanent"] is True
    assert u_res["memory_only"] is False
    v4 = SovereignVault(vault_path=vault_path)
    assert v4.status(now=t_re + 100 * 86_400.0)["sealed"] is False
    assert v4.status(now=t_re + 100 * 86_400.0)["persist_permanent"] is True

    # 5. 用户显式选择 7 天租期 (allow_extended_ttl=True) 不应再被截断为 24h
    t_7d_start = t_re + 120.0
    u7 = v4.unseal(
        totp_code=compute_totp(totp_sec, timestamp=t_7d_start),
        auth_method="password",
        master_password="StrongPassword2026!",
        ttl_seconds=7 * 86_400,
        persist_permanent=False,
        allow_extended_ttl=True,
        now=t_7d_start,
    )
    assert u7["disk_ttl_seconds"] == 7 * 86_400
    v5 = SovereignVault(vault_path=vault_path)
    assert v5.status(now=t_7d_start + 3 * 86_400.0)["sealed"] is False
    assert v5.status(now=t_7d_start + 8 * 86_400.0)["sealed"] is True


def test_wasserstein_ndtri_numpy_fallback_matches_scipy() -> None:
    """P0: wasserstein_manifold._ndtri_numpy 纯 NumPy 兜底与 scipy.special.ndtri 最大误差必须 < 1e-8。"""
    from quant_system.experimental.wasserstein_manifold import _ndtri_numpy, ndtri

    grid = np.linspace(1e-6, 1.0 - 1e-6, 2000, dtype=np.float64)
    approx = _ndtri_numpy(grid)
    ref = ndtri(grid)
    assert np.all(np.isfinite(approx))
    assert float(np.max(np.abs(approx - ref))) < 1e-8


def test_estimate_rough_hurst_clamps_extreme_amplitudes_without_overflow_warning() -> None:
    """P1: 极端大幅值收益序列输入 estimate_rough_hurst 时绝不产生 float64 overflow RuntimeWarning。"""
    import warnings

    extreme = np.array([1e200, -1e200, 1e180, -1e180] * 15, dtype=np.float64)
    with warnings.catch_warnings():
        warnings.simplefilter("error", RuntimeWarning)
        h, interm = estimate_rough_hurst(extreme)
    assert 0.05 <= h <= 0.95
    assert 0.0 <= interm <= 2.0


def test_execution_fsm_target_tp_full_charges_conservative_taker_fee(tmp_path: Path) -> None:
    """P1: TARGET_TP_FULL 主动触发平仓统一按保守 TAKER_FEE_RATE 记账，不低估摩擦成本。"""
    from quant_system.prism_core.alpha_x.execution_fsm import ConvexityExecutionFSM, TAKER_FEE_RATE

    fsm = ConvexityExecutionFSM(state_path=tmp_path / "alpha_x_state.json", initial_capital_usd=10_000.0)
    fsm.state["positions"]["BTCUSDT"] = {
        "symbol": "BTCUSDT",
        "side": "LONG",
        "quantity": 0.1,
        "entry_price": 50_000.0,
        "mark_price": 50_000.0,
        "isolated_margin_usd": 1_000.0,
        "leverage": 5,
        "server_stop_price": 49_000.0,
        "take_profit_price": 55_000.0,
        "liq_price": 40_000.0,
        "r_unit": 1_000.0,
        "entry_fee_usd": 1.0,
        "opened_utc": "2026-12-01T00:00:00Z",
    }
    rec = fsm._close_full("BTCUSDT", exit_price=55_000.0, reason="TARGET_TP_FULL", liquidated=False, ts="2026-12-02T00:00:00Z")
    expected_exit_fee = 0.1 * 55_000.0 * TAKER_FEE_RATE
    assert abs(float(fsm.state["fees_paid_usd"]) - expected_exit_fee) < 1e-4
    assert rec["reason"] == "TARGET_TP_FULL"


