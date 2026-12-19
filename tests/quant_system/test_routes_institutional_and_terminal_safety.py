"""针对 7 项 P0/P1 安全与去假数据修复的离线回归测试：
- P0-1: trading_terminal/service.py 拒绝伪 TWAP/VWAP/STOP_LIMIT/POST_ONLY/Bracket 降级执行与 live 模拟盘净值定仓
- P0-2: routes_institutional.py 零硬编码假数据（无假 Ledoit-Wolf、无 BS 合成期权链、无静态 Carry 样例）
- P0-3: shadow_paper_bridge.py / routes_research_os.py decide_live_candidate 二次确认与门禁达标约束
- P1-4: deribit_options_pricer.py _is_zombie_option_row 保留 open_interest>0 & best_bid>0 的零 24h 成交远月合约
- P1-5: l2_tick_recorder.py record_barrier_l2_snapshots 拦截无盘口档位的普通扫描行
- P1-6: prediction_ledger.py settle_market 到期自动回填已早退单据的 Brier 分
- P1-7: binance_prediction_client.py clear_reconciling_state 防 CORRUPT_WAL / 错 cid 误解除冻结
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from quant_system.dashboard import routes_institutional
from quant_system.prediction.binance_prediction_client import BinancePredictionClient
from quant_system.prediction.deribit_options_pricer import _is_zombie_option_row
from quant_system.prediction.l2_tick_recorder import record_barrier_l2_snapshots
from quant_system.prediction.prediction_ledger import PredictionPaperLedger
from quant_system.research_os.shadow_paper_bridge import ShadowPaperBridge
from quant_system.trading_terminal.service import TradingTerminalService


def _make_offline_terminal(tmp_path: Path) -> TradingTerminalService:
    svc = TradingTerminalService(
        runtime_dir=tmp_path / "terminal",
        runtime_config_path=tmp_path / "user_config.json",
        secrets_path=tmp_path / "secrets.enc",
    )
    fake_book = {
        "ok": True,
        "market": "crypto",
        "symbol": "BTCUSDT",
        "feed_source": "binance_live_l2",
        "bid": 95000.0,
        "ask": 95010.0,
        "mid_price": 95005.0,
        "last_price": 95005.0,
        "spread_bps": 1.05,
        "bids": [[95000.0, 2.0]],
        "asks": [[95010.0, 2.0]],
    }
    svc.get_book_and_trades = lambda market, symbol, force=False: dict(fake_book)  # type: ignore[method-assign]
    return svc


# ──────────────────── P0-1: 交易终端伪高级订单 Fail-Closed ────────────────────
@pytest.mark.parametrize(
    "kwargs",
    [
        {"order_type": "TWAP"},
        {"order_type": "VWAP"},
        {"order_type": "STOP_LIMIT", "stop_price": 94000.0},
        {"order_type": "POST_ONLY"},
        {"order_type": "LIMIT", "post_only": True},
        {"order_type": "LIMIT", "reduce_only": True},
        {"order_type": "LIMIT", "tif": "IOC"},
        {"order_type": "LIMIT", "stop_loss_price": 92000.0, "take_profit_price": 99000.0},
    ],
)
def test_p0_1_terminal_rejects_unimplemented_execution_features(tmp_path: Path, kwargs: dict) -> None:
    svc = _make_offline_terminal(tmp_path)
    code, res = svc.submit_order(
        market="crypto",
        symbol="BTCUSDT",
        side="BUY",
        size_mode="usd",
        amount=100.0,
        limit_price=95000.0,
        mode="paper",
        **kwargs,
    )
    assert code == 400
    assert res["ok"] is False
    assert res["code"] == "UNSUPPORTED_EXECUTION_FEATURE"
    assert res["unsupported_features"]


def test_p0_1_terminal_live_rejects_paper_equity_sizing_and_preview_marks_non_executable(tmp_path: Path) -> None:
    svc = _make_offline_terminal(tmp_path)

    # live 模式绝不允许用模拟盘净值估算 nav_pct / risk_r
    for sm in ("nav_pct", "risk_r"):
        code_p, res_p = svc.preview_order(
            market="crypto", symbol="BTCUSDT", side="BUY", order_type="LIMIT", size_mode=sm, amount=5.0, mode="live"
        )
        assert code_p == 400 and res_p["code"] == "LIVE_EQUITY_SIZING_UNSUPPORTED"

        code_s, res_s = svc.submit_order(
            market="crypto", symbol="BTCUSDT", side="BUY", order_type="LIMIT", size_mode=sm, amount=5.0, mode="live"
        )
        assert code_s == 400 and res_s["code"] == "LIVE_EQUITY_SIZING_UNSUPPORTED"

    # preview 对未实装特性必须诚实标 executable=False
    code_twap, res_twap = svc.preview_order(
        market="crypto", symbol="BTCUSDT", side="BUY", order_type="TWAP", size_mode="usd", amount=500.0, mode="paper"
    )
    assert code_twap == 200
    assert res_twap["executable"] is False
    assert "order_type=TWAP" in res_twap["unsupported_features"]

    # 传非数字价格不得抛出 500
    code_bad, res_bad = svc.preview_order(
        market="crypto", symbol="BTCUSDT", side="BUY", order_type="LIMIT", size_mode="usd", amount=100.0, limit_price="not_a_number"  # type: ignore[arg-type]
    )
    assert code_bad == 400 and res_bad["code"] == "INVALID_LIMIT_PRICE"


# ──────────────────── P0-2: 机构路由零硬编码假数据 ────────────────────
def test_p0_2_routes_institutional_no_synthetic_fake_data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_srv = SimpleNamespace(
        paper_state_path=tmp_path / "missing_tradfi.json",
        crypto_paper_state_path=tmp_path / "missing_crypto.json",
        runtime_config_path=tmp_path / "missing_cfg.json",
        secrets_path=tmp_path / "missing_sec.enc",
        options_snapshots_dir=tmp_path / "missing_opra",
    )

    # 1) 美股期权链：无真实 OPRA 且无嘉信实连时严禁返回 Black-Scholes 合成链
    from quant_system.broker import schwab_oauth

    monkeypatch.setattr(schwab_oauth, "ready", lambda: False)
    opt = routes_institutional.build_options_chain_payload(fake_srv, symbol="SPY", dte_days=30)
    assert opt["ok"] is True
    assert opt["available"] is False
    assert opt["source"] == "unavailable"
    assert opt["chain"] == []
    assert opt["term_structure"] == []
    assert opt["atm_iv_pct"] is None

    # 2) 加密 Carry：无真实 omni scan 缓存时严禁回退硬编码 BTCUSDT 96500 假样本
    import quant_system.paths as paths_mod

    monkeypatch.setattr(paths_mod, "CRYPTO_OMNI_SCAN_PATH", tmp_path / "missing_omni_scan.json")
    carry = routes_institutional.build_crypto_carry_payload(fake_srv)
    assert carry["ok"] is True
    assert carry["available"] is False
    assert carry["source"] == "no_live_scan_cache"
    assert carry["rows"] == []

    # 3) 组合风控分析：无历史收益矩阵时严禁返回硬编码 Ledoit-Wolf VaR/相关性/压力测试
    monkeypatch.setattr(
        routes_institutional,
        "_collect_unified_positions",
        lambda _srv: (
            [
                {
                    "symbol": "BTCUSDT",
                    "market": "crypto",
                    "source": "paper",
                    "side": "LONG",
                    "signed_notional_usd": 2000.0,
                    "abs_notional_usd": 2000.0,
                    "unrealized_pnl_usd": 50.0,
                    "funding_pnl_usd": -2.0,
                    "fee_usd": 1.0,
                }
            ],
            10000.0,
            {"total_nav_usd": 10000.0, "crypto_funding_usd": 0.0, "crypto_fees_usd": 0.0},
        ),
    )
    pa = routes_institutional.build_portfolio_analytics_payload(fake_srv)
    assert pa["ok"] is True
    assert pa["cov_available"] is False
    assert pa["risk_metrics"]["available"] is False
    assert pa["risk_metrics"]["var_95_1d_usd"] is None
    assert pa["correlation_matrix"]["values"] == []
    assert pa["stress_tests"] == []
    assert pa["exposure"]["gross_usd"] == 2000.0


# ──────────────────── P0-3: Shadow 候选审批门禁 ────────────────────
def test_p0_3_shadow_decide_candidate_requires_confirm_and_gate_passed(tmp_path: Path) -> None:
    bridge = ShadowPaperBridge(base_dir=tmp_path / "research_os")
    candidates = [
        {
            "candidate_id": "cand-unready",
            "status": "pending_human_approval",
            "requires_human_unlock": True,
            "shadow_metrics": {"step_count": 2, "gate_passed": False},
        },
        {
            "candidate_id": "cand-ready",
            "status": "pending_human_approval",
            "requires_human_unlock": True,
            "shadow_metrics": {"step_count": 10, "gate_passed": True},
        },
    ]
    bridge.candidates_path.write_text(json.dumps(candidates), encoding="utf-8")

    # 缺 confirm_approval=True 必须拒绝 approve
    r1 = bridge.decide_live_candidate(candidate_id="cand-ready", decision="approve")
    assert r1["ok"] is False and r1["code"] == "APPROVAL_CONFIRM_REQUIRED"

    # 即使有 confirm_approval=True，未通过影跑门禁的候选包也严禁批准
    r2 = bridge.decide_live_candidate(candidate_id="cand-unready", decision="approve", confirm_approval=True)
    assert r2["ok"] is False and r2["code"] == "GATE_NOT_PASSED"

    # 拒绝无需 confirm_approval
    r3 = bridge.decide_live_candidate(candidate_id="cand-unready", decision="reject", note="样本不足")
    assert r3["ok"] is True and r3["candidate"]["status"] == "rejected"

    # 达标 + 二次确认 → 仅做纸面审批留痕，live_execution_enabled 恒为 False
    r4 = bridge.decide_live_candidate(candidate_id="cand-ready", decision="approve", confirm_approval=True, note="人工审核通过")
    assert r4["ok"] is True
    assert r4["candidate"]["status"] == "approved"
    assert r4["candidate"]["live_execution_enabled"] is False


# ──────────────────── P1-4: Deribit 僵尸过滤器不误杀有 OI/买盘的远月合约 ────────────────────
def test_p1_4_deribit_zombie_filter_keeps_zero_volume_with_oi_and_bid() -> None:
    assert _is_zombie_option_row({"open_interest": 25.0, "volume": 0.0, "best_bid": 0.02, "mark_iv": 55.0}) is False
    assert _is_zombie_option_row({"open_interest": 0.0, "volume": 0.0, "best_bid": 0.02, "mark_iv": 55.0}) is True
    assert _is_zombie_option_row({"open_interest": 25.0, "volume": 10.0, "best_bid": 0.0, "mark_iv": 55.0}) is True
    assert _is_zombie_option_row({"open_interest": 25.0, "volume": 10.0, "best_bid": 0.02, "mark_iv": 0.0}) is True


# ──────────────────── P1-5: 障碍 L2 录制器过滤无盘口档位行 ────────────────────
def test_p1_5_barrier_l2_recorder_skips_rows_without_orderbook_levels(tmp_path: Path) -> None:
    t0 = datetime(2026, 12, 18, 12, 0, 0, tzinfo=timezone.utc)
    res = record_barrier_l2_snapshots(
        [
            {"market_id": "legacy_scan_no_book", "asset": "BTC", "payoff_type": "ONE_TOUCH"},
            {"market_id": "empty_book_row", "asset": "BTC", "bids": [], "asks": []},
        ],
        base_dir=tmp_path,
        now_utc=t0,
    )
    assert res["ok"] is True
    assert res["recorded"] == 0
    assert res["file"] == ""


# ──────────────────── P1-6: settle_market 到期自动回填已早退单的 Brier ────────────────────
def test_p1_6_settle_market_backfills_early_exit_brier(tmp_path: Path) -> None:
    t0 = datetime(2026, 12, 18, 10, 0, 0, tzinfo=timezone.utc)
    ledger = PredictionPaperLedger(ledger_path=tmp_path / "ledger.json", initial_capital=1000.0)
    opened = ledger.place_paper_bet(
        market_id="deribit_btc_100k",
        question="Will BTC hit $100k by Dec 31?",
        side="YES",
        entry_prob=0.45,
        calibrated_prob_side=0.60,
        stake_usd=20.0,
        extra_meta={"strategy_pillar": "DERIBIT_SURFACE", "end_date": "2026-12-31T08:00:00+00:00"},
        now=t0,
    )
    assert opened["ok"] is True

    exited = ledger.close_position_early(
        market_id="deribit_btc_100k",
        exit_prob=0.55,
        reason="TAKE_PROFIT",
        now=datetime(2026, 12, 20, 10, 0, 0, tzinfo=timezone.utc),
    )
    assert exited["ok"] is True
    assert exited["closed"]["pending_brier_backfill"] is True
    assert exited["closed"]["model_brier"] is None

    # 到期后官方公布结算结果调用 settle_market：即使活跃持仓已平掉，仍应自动回填该早退单的 Brier
    settled_res = ledger.settle_market(
        market_id="deribit_btc_100k",
        outcome_yes_won=True,
        now=datetime(2026, 12, 31, 9, 0, 0, tzinfo=timezone.utc),
    )
    assert settled_res["ok"] is True
    assert settled_res["early_exit_brier_backfilled"] == 1
    assert settled_res["model_brier"] == pytest.approx((0.60 - 1.0) ** 2, abs=1e-4)

    reloaded = PredictionPaperLedger(ledger_path=tmp_path / "ledger.json", initial_capital=1000.0)
    rec = reloaded.state["settled"][0]
    assert rec["pending_brier_backfill"] is False
    assert rec["expiry_outcome_won"] is True
    assert rec["model_brier"] == pytest.approx(0.16, abs=1e-4)


# ──────────────────── P1-7: Binance WAL 损坏冻结防任意 cid 误清 ────────────────────
def test_p1_7_binance_corrupt_wal_cannot_be_cleared_by_arbitrary_cid(tmp_path: Path) -> None:
    wal = tmp_path / "binance_wal.json"
    wal.write_text("{corrupt json!!!", encoding="utf-8")
    client = BinancePredictionClient(api_key="k", api_secret="s", wal_path=wal)

    st0 = client.get_wal_status()
    assert st0["reconciling_frozen"] is True
    assert st0["frozen_client_order_id"] == "CORRUPT_WAL"

    # 传任意 cid 且未显式 allow_reset_corrupt=True → 绝不得解除冻结
    attempt = client.clear_reconciling_state("arbitrary_cid_123")
    assert attempt["cleared"] is False
    assert attempt["error"] == "CORRUPT_WAL_RESET_REQUIRED"
    assert attempt["reconciling_frozen"] is True
    assert client.get_wal_status()["reconciling_frozen"] is True

    # 显式 allow_reset_corrupt=True 人工复位才可解冻
    reset = client.clear_reconciling_state("manual_corrupt_reset", allow_reset_corrupt=True)
    assert reset["cleared"] is True
    assert reset["reconciling_frozen"] is False
    assert client.get_wal_status()["reconciling_frozen"] is False


# ──────────────────── 预测历史归档只读查看 & 路径穿越防护 ────────────────────
def test_prediction_archive_readonly_list_detail_and_path_traversal_blocked(tmp_path: Path) -> None:
    from quant_system.dashboard import routes_prediction_lab

    adir = tmp_path / "archive"
    adir.mkdir(parents=True, exist_ok=True)
    # 在上级目录放一个模拟的活跃 V2 账本，验证绝不能越界读取或修改
    active_v2 = tmp_path / "prediction_paper_ledger.json"
    active_v2.write_text(json.dumps({"schema_version": 2, "cohort": "v2_clean", "cash_usd": 927.0}), encoding="utf-8")

    v1_file = adir / "prediction_paper_ledger_v1_pre_clean_20261218_161941.json"
    v1_file.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "cohort": "legacy_v1",
                "initial_capital_usd": 1000.0,
                "cash_usd": 1050.0,
                "realized_pnl_usd": 139.58,
                "positions": [{"market_id": "open-1", "question": "Open Q", "side": "YES", "entry_prob": 0.5, "stake_usd": 20.0, "shares": 40.0}],
                "settled": [
                    {"market_id": "m-1", "question": "Will BTC hit 100k?", "side": "YES", "entry_prob": 0.7, "pnl_usd": 12.5, "outcome_won": True},
                ],
                "arb_baskets": [{"arb_id": "arb-1"}],
            }
        ),
        encoding="utf-8",
    )

    items = routes_prediction_lab._list_archived_prediction_ledgers(adir)
    assert len(items) == 1
    assert items[0]["filename"] == v1_file.name
    assert items[0]["settled_count"] == 1
    assert items[0]["open_count"] == 1
    assert items[0]["realized_pnl_usd"] == 139.58
    assert items[0]["read_only"] is True

    code_ok, detail = routes_prediction_lab._load_archived_prediction_ledger(v1_file.name, adir)
    assert code_ok == 200
    assert detail["ok"] is True
    assert detail["read_only"] is True
    assert detail["excluded_from_v2_calibration"] is True
    assert len(detail["settled"]) == 1 and detail["settled"][0]["market_id"] == "m-1"
    assert len(detail["positions"]) == 1

    # 恶意路径穿越与非 json 文件一律 400 拒绝
    for bad in ("../prediction_paper_ledger.json", "..\\secrets.enc", "a/b.json", "foo.txt", ""):
        code_bad, err_doc = routes_prediction_lab._load_archived_prediction_ledger(bad, adir)
        assert code_bad == 400
        assert err_doc["ok"] is False
        assert err_doc["code"] == "INVALID_ARCHIVE_FILENAME"

    # 不存在的归档返回 404
    code_404, err_404 = routes_prediction_lab._load_archived_prediction_ledger("missing.json", adir)
    assert code_404 == 404 and err_404["code"] == "ARCHIVE_NOT_FOUND"

