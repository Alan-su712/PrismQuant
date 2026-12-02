"""跨三市场「生存优先 · 容错边际 · 反手痒纪律」引擎与接口专项回归测试。"""

from __future__ import annotations

import json
import threading
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

from quant_system.dashboard.server import create_server
from quant_system.runtime_config import UserRuntimeConfig, save_runtime_config
from quant_system.survival_discipline import compute_survival_discipline_report


def test_barbell_fortress_vs_fragile_scoring_and_do_nothing_benchmark() -> None:
    """稳健 90/10 杠铃应获 FORTRESS 高分；高倍杠杆 + 超配实验仓 + 跑输基准应触发明确警告并降分。"""
    now = datetime(2026, 12, 2, 12, 0, 0, tzinfo=timezone.utc)

    # 1) 稳健杠铃：美股 $9,000 核心 + 预测 $1,000（10% 实验层），1x 现货，样本 35 笔，跑赢基准
    cfg_safe = UserRuntimeConfig(
        paper_capital_usd=9000.0,
        crypto_exec_mode="spot",
        futures_leverage=1,
        prediction_alpha_mode="route_a_multi_alpha",
        prediction_allow_mid_sl=False,
        observation_started_utc=(now - timedelta(days=5)).isoformat(timespec="seconds"),
        observation_window_days=14,
    )
    rep_safe = compute_survival_discipline_report(
        cfg=cfg_safe,
        tradfi_ledger={"equity_usd": 9000.0, "cash_usd": 4000.0, "trade_count": 35, "fees_paid_usd": 12.5},
        crypto_futures_ledger={"equity_usd": 0.0, "positions": {}},
        prediction_ledger={"equity_usd": 1000.0, "positions": [], "settled": []},
        slow_lp_state={"active_quotes": [{"market_id": "m1"}], "total_fills": 2},
        curves={"paper_equity": [{"return_pct": 0.0, "spy_return_pct": 0.0}, {"return_pct": 4.5, "spy_return_pct": 3.0}]},
        now=now,
    )
    assert rep_safe["ok"] is True
    assert rep_safe["survival_grade"] == "FORTRESS"
    assert rep_safe["room_for_error_score"] == 100
    assert rep_safe["barbell"]["core_share_pct"] == 90.0
    assert rep_safe["barbell"]["satellite_share_pct"] == 10.0
    assert rep_safe["survival_floor_pct"] == 90.0
    assert rep_safe["do_nothing_benchmark"]["alpha_vs_do_nothing_pct"] == 1.5
    assert rep_safe["observation_window"]["active"] is True
    assert rep_safe["observation_window"]["elapsed_days"] == 5.0
    assert rep_safe["observation_window"]["remaining_days"] == 9.0

    # 2) 脆弱激进结构：25x 杠杆 + 实验沙盒超配 (>40%) + 5m 模式 + 开启盘中止损 + 跑输基准
    cfg_risky = UserRuntimeConfig(
        paper_capital_usd=5000.0,
        crypto_exec_mode="usdm_futures",
        futures_leverage=25,
        prediction_alpha_mode="legacy_5m_twap",
        prediction_allow_mid_sl=True,
    )
    rep_risky = compute_survival_discipline_report(
        cfg=cfg_risky,
        tradfi_ledger={"equity_usd": 5000.0, "cash_usd": 1000.0, "trade_count": 5},
        crypto_futures_ledger={
            "equity_usd": 4000.0,
            "positions": {"BTCUSDT": {"margin_usd": 2500.0, "notional_usd": 50000.0}},
            "fees_paid_usd": 85.0,
        },
        prediction_ledger={"equity_usd": 2500.0, "positions": [], "settled": [{"stake_usd": 40.0, "entry_prob": 0.5, "entry_slippage_bps": 50}]},
        slow_lp_state={"active_quotes": [], "total_fills": 0},
        curves={"paper_equity": [{"return_pct": -4.2, "spy_return_pct": 1.8}]},
        now=now,
    )
    assert rep_risky["survival_grade"] == "FRAGILE"
    assert rep_risky["room_for_error_score"] <= 45
    assert rep_risky["barbell"]["satellite_share_pct"] == 50.0
    assert rep_risky["survival_floor_pct"] == 50.0
    assert rep_risky["friction_audit"]["estimated_friction_usd"] > 85.0
    assert len(rep_risky["warnings_cn"]) >= 4


def test_survival_http_status_and_observation_window_endpoints(tmp_path: Path) -> None:
    """/api/status、/api/survival/discipline 与 POST /api/survival/observation 须端到端打通并持久化。"""
    cfg_p = tmp_path / "user_config.json"
    save_runtime_config(UserRuntimeConfig(paper_capital_usd=10000.0), cfg_p)
    srv = create_server(
        "127.0.0.1",
        0,
        runtime_config_path=cfg_p,
        secrets_path=tmp_path / "secrets.json",
        paper_ledger_path=tmp_path / "paper_ledger.json",
        status_path=tmp_path / "status.json",
        enable_background_feeds=False,
    )
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        base = f"http://127.0.0.1:{srv.server_port}"
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

        # 1) /api/status 必须内嵌 survival_discipline 字段
        with opener.open(f"{base}/api/status", timeout=5) as r:
            st = json.loads(r.read().decode("utf-8"))
        assert isinstance(st.get("survival_discipline"), dict)
        assert st["survival_discipline"]["ok"] is True
        assert st["survival_discipline"]["observation_window"]["active"] is False

        # 2) 拉取 CSRF Token 后 POST /api/survival/observation 开启 7 天静默观察期
        csrf = getattr(srv, "csrf_token", "")
        req = urllib.request.Request(
            f"{base}/api/survival/observation",
            data=json.dumps({"action": "start", "days": 7}).encode("utf-8"),
            headers={"Content-Type": "application/json", "X-PrismQuant-Token": csrf, "Origin": base},
            method="POST",
        )
        with opener.open(req, timeout=5) as r:
            res = json.loads(r.read().decode("utf-8"))
        assert res["ok"] is True
        assert res["survival_discipline"]["observation_window"]["active"] is True
        assert res["survival_discipline"]["observation_window"]["target_days"] == 7

        # 3) GET /api/survival/discipline 读取持久化状态
        with opener.open(f"{base}/api/survival/discipline", timeout=5) as r:
            disc = json.loads(r.read().decode("utf-8"))
        assert disc["ok"] is True
        assert disc["observation_window"]["active"] is True

        # 4) 清除观察期
        req_clr = urllib.request.Request(
            f"{base}/api/survival/observation",
            data=json.dumps({"action": "clear"}).encode("utf-8"),
            headers={"Content-Type": "application/json", "X-PrismQuant-Token": csrf, "Origin": base},
            method="POST",
        )
        with opener.open(req_clr, timeout=5) as r:
            res_clr = json.loads(r.read().decode("utf-8"))
        assert res_clr["ok"] is True
        assert res_clr["survival_discipline"]["observation_window"]["active"] is False
    finally:
        srv.shutdown()
        srv.server_close()
