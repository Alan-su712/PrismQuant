"""监工红队复审返工回归测试：
1. init_supervisor.runtime_dir() 在未传/默认 app_dir 时必须优先响应 PRISMQUANT_RUNTIME_DIR（防止 Program Files 只读崩溃）；
2. execute_deribit_surface_paper_entries 二次防线必须执行动态 0.75*daily_sigma_pct 距离护栏与 effective_min_edge_pct 核验；
3. ETH $1,200 深虚值 TOUCH_DOWN 偏度跳跃去偏折算（BARRIER_SKEW_DIFFUSION_WEIGHT=0.35）精确数学边界核验。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from quant_system.ops import init_supervisor
from quant_system.prediction.deribit_options_pricer import (
    BARRIER_SKEW_DIFFUSION_WEIGHT,
    POLYMARKET_BINANCE_1M_HOURS,
    build_deribit_surface_from_rows,
    execute_deribit_surface_paper_entries,
    price_crypto_strike_from_surface,
)
from quant_system.prediction.prediction_ledger import PredictionPaperLedger


def test_init_supervisor_respects_prismquant_runtime_dir_env(tmp_path: Path, monkeypatch: Any) -> None:
    """桌面一体机安装至只读 Program Files 后，init_supervisor.runtime_dir() 必须优先响应 PRISMQUANT_RUNTIME_DIR。"""
    embedded_rt = tmp_path / "embedded_rt"
    monkeypatch.setenv("PRISMQUANT_RUNTIME_DIR", str(embedded_rt))
    assert init_supervisor.runtime_dir() == (embedded_rt / "quant_system").resolve()
    assert init_supervisor.runtime_dir(init_supervisor.default_app_dir()) == (embedded_rt / "quant_system").resolve()

    explicit_app = tmp_path / "explicit_app"
    assert init_supervisor.runtime_dir(explicit_app) == explicit_app / ".runtime" / "quant_system"


def test_execute_entries_dynamic_high_vol_wick_and_edge_defense(tmp_path: Path) -> None:
    """二次防线：高波动率 (88% IV -> 3.45% 禁入阈值) 下 dist=2.81%>2.2% 的 TOUCH BET_NO 仍必须拦截，低 Edge 亦拦截。"""
    now = datetime(2026, 12, 18, 18, 11, 0, tzinfo=timezone.utc)
    ledger = PredictionPaperLedger(ledger_path=tmp_path / "ledger.json", initial_capital=1000.0)
    end_dt = (now + timedelta(days=2)).isoformat(timespec="seconds")

    fake_scan = {
        "rows": [
            {
                "market_id": "high_vol_touch_no_bypass",
                "question": "Will Ethereum reach $1,625?",
                "asset": "ETH",
                "underlying_symbol": "ETHUSDT",
                "payoff_type": "TOUCH_UP",
                "action": "BET_NO",
                "book_source": "CLOB_L2",
                "clob_depth_ok": True,
                "entry_price_prob": 0.30,
                "calibrated_prob_no": 0.45,
                "deribit_prob_yes": 0.55,
                "market_prob_yes": 0.70,
                "deribit_iv_p_pct": 88.0,
                "net_edge_pct": 12.0,
                "suggested_stake_usd": 35.0,
                "spot_price": 1580.0,
                "strike_usd": 1625.0,
                "wick_guard_blocked_no": False,
                "end_date": end_dt,
            },
            {
                "market_id": "far_touch_yes_low_edge",
                "question": "Will Bitcoin reach $56,000?",
                "asset": "BTC",
                "underlying_symbol": "BTCUSDT",
                "payoff_type": "TOUCH_UP",
                "action": "BET_YES",
                "book_source": "CLOB_L2",
                "clob_depth_ok": True,
                "entry_price_prob": 0.30,
                "calibrated_prob_yes": 0.40,
                "deribit_prob_yes": 0.42,
                "market_prob_yes": 0.30,
                "net_edge_pct": 5.0,
                "effective_min_edge_pct": 6.5,
                "suggested_stake_usd": 35.0,
                "spot_price": 45694.0,
                "strike_usd": 56000.0,
                "end_date": end_dt,
            },
            {
                "market_id": "far_touch_yes_ok_capped",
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
                "effective_min_edge_pct": 6.5,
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
    assert [p["market_id"] for p in placed] == ["far_touch_yes_ok_capped"]
    assert placed[0]["stake_usd"] <= 24.0


def test_eth_1200_touch_down_skew_discount_exact_bounds() -> None:
    """精确数学核验：ATM=58%, Strike=91.9%, weight=0.35 -> prob_yes 由 0.2295 折算至 0.1081（砍掉 >0.10 且 <0.14）。"""
    now = datetime(2026, 12, 18, 20, 0, 0, tzinfo=timezone.utc)
    rows = [
        {"instrument_name": f"ETH-01JAN27-{k}-{t}", "mark_iv": iv, "underlying_price": 1498.0, "index_price": 1498.0, "open_interest": 150.0, "volume": 25.0, "best_bid": 0.02}
        for k, iv, t in [(1100, 99.0, "P"), (1200, 91.9, "P"), (1350, 72.0, "P"), (1500, 58.0, "C"), (1650, 59.0, "C"), (1800, 62.0, "C")]
    ]
    surf = build_deribit_surface_from_rows("ETH", rows, now=now)
    p = price_crypto_strike_from_surface(
        surface=surf,
        strike_usd=1200.0,
        payoff_type="TOUCH_DOWN",
        target_t_yr=13.37 / 365.0,
        vrp_ratio=1.0,
        monitoring_interval_hours=POLYMARKET_BINANCE_1M_HOURS,
    )
    assert p is not None
    expected_diff = round(p["atm_iv_p_pct"] + BARRIER_SKEW_DIFFUSION_WEIGHT * (p["iv_p_pct"] - p["atm_iv_p_pct"]), 2)
    assert abs(p["iv_diffusion_p_pct"] - expected_diff) <= 0.15

    flat = {
        "currency": "ETH",
        "spot_price": 1498.0,
        "forward_price": 1498.0,
        "atm_iv": p["iv_p_pct"] / 100.0,
        "expiries": [{"t_yr": 13.37 / 365.0, "fwd": 1498.0, "atm_iv": p["iv_p_pct"] / 100.0, "points": [(1200.0, p["iv_p_pct"] / 100.0), (1500.0, p["iv_p_pct"] / 100.0)]}],
    }
    p_unadj = price_crypto_strike_from_surface(
        surface=flat,
        strike_usd=1200.0,
        payoff_type="TOUCH_DOWN",
        target_t_yr=13.37 / 365.0,
        vrp_ratio=1.0,
        monitoring_interval_hours=POLYMARKET_BINANCE_1M_HOURS,
    )
    assert p_unadj is not None
    assert p["prob_yes"] < p_unadj["prob_yes"] - 0.10
    assert p["prob_yes"] < 0.14


def test_schwab_oauth_respects_secrets_dir_and_keeps_monkeypatch_compat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """schwab_oauth.resolve_store_path 必须响应 PRISMQUANT_SECRETS_DIR 隔离宿主机，同时兼容 STORE_PATH monkeypatch。"""
    from quant_system.broker import schwab_oauth

    sec_dir = tmp_path / "portable_secrets"
    monkeypatch.setenv("PRISMQUANT_SECRETS_DIR", str(sec_dir))
    resolved = schwab_oauth.resolve_store_path()
    assert resolved.resolve() == (sec_dir / "schwab-oauth.dpapi").resolve()
    assert schwab_oauth.ready() is False
    health = schwab_oauth.get_token_health()
    assert health["configured"] is False

    # 兼容既有单测 monkeypatch schwab_oauth.STORE_PATH
    custom_store = tmp_path / "custom" / "schwab-oauth.dpapi"
    monkeypatch.setattr(schwab_oauth, "STORE_PATH", custom_store)
    assert schwab_oauth.resolve_store_path().resolve() == custom_store.resolve()


def test_ops_soak_go_live_and_supervisor_venue_honor_runtime_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """soak/go_live/init_supervisor 在未显式传 app_dir 时必须响应 PRISMQUANT_RUNTIME_DIR，绝不写只读安装目录。"""
    import json

    from quant_system.ops import go_live, init_supervisor, soak

    rt_base = tmp_path / "user_runtime"
    monkeypatch.setenv("PRISMQUANT_RUNTIME_DIR", str(rt_base))
    expected_rt = (rt_base / "quant_system").resolve()

    assert soak.soak_dir(None).resolve() == (expected_rt / soak.SOAK_DIR_NAME).resolve()
    assert go_live._resolve_go_live_runtime_dir(None).resolve() == expected_rt

    # _resolve_all_markets_us_venue 优先读 runtime_dir/user_config.json
    expected_rt.mkdir(parents=True, exist_ok=True)
    (expected_rt / "user_config.json").write_text(json.dumps({"venue": "ibkr"}), encoding="utf-8")
    assert init_supervisor._resolve_all_markets_us_venue(None) == "ibkr"

    # go_live drill 与 evidence 均落入 PRISMQUANT_RUNTIME_DIR
    cfg_path = expected_rt / "user_config.json"
    sec_path = tmp_path / "sec" / "app-secrets.dpapi"
    ev = go_live.run_go_live_check(
        app_dir=None,
        runtime_config_path=cfg_path,
        secrets_path=sec_path,
    )
    assert Path(ev["evidence_path"]).resolve().parent == (expected_rt / "go_live_evidence").resolve()
    assert (expected_rt / "go_live_drill").is_dir()


def test_dashboard_auth_status_is_fresh_when_isolated_env_is_empty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """隔离环境下 PRISMQUANT_RUNTIME_DIR 与 PRISMQUANT_SECRETS_DIR 均为空时，/api/auth/status 必须识别为全新工作区。"""
    import json
    import threading
    import urllib.request

    from quant_system.dashboard.server import create_server

    sec_dir = tmp_path / "empty_secrets"
    rt_dir = tmp_path / "empty_runtime"
    monkeypatch.setenv("PRISMQUANT_SECRETS_DIR", str(sec_dir))
    monkeypatch.setenv("PRISMQUANT_RUNTIME_DIR", str(rt_dir))

    srv = create_server(
        "127.0.0.1",
        0,
        status_path=rt_dir / "quant_system" / "status.json",
        paper_ledger_path=rt_dir / "quant_system" / "paper" / "ledger.json",
        live_ledger_path=rt_dir / "quant_system" / "live" / "ledger.json",
        runtime_config_path=rt_dir / "quant_system" / "user_config.json",
        secrets_path=sec_dir / "app-secrets.dpapi",
        logs_dir=rt_dir / "quant_system" / "logs",
    )
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"http://127.0.0.1:{srv.server_port}/api/auth/status", timeout=5) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        assert payload["ok"] is True
        assert payload["totp_enrolled"] is False
        assert payload["onboarding_completed"] is False
        assert payload["should_show_onboarding"] is True
    finally:
        srv.shutdown()
        srv.server_close()
        th.join(timeout=3)
