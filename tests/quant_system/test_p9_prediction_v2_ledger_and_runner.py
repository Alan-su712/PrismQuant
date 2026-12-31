"""Phase IX Lane 2 回归测试：纯净 V2 账本、真实费率/滑点、跨币高 Beta 硬锁、Runner/Autopilot/LP/WS 加固。"""

from __future__ import annotations

import asyncio
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from quant_system.dashboard.autopilot_orchestrator import AutopilotOrchestrator
from quant_system.prediction.auto_runner import PredictionAutoRunner
from quant_system.prediction.dual_ws_feed import (
    ClobTokenBookState,
    DualWebSocketFeed,
    parse_polymarket_ws_message,
)
from quant_system.prediction.prediction_ledger import (
    DEFAULT_POLYGON_GAS_USD,
    PredictionPaperLedger,
    archive_and_start_v2_clean_ledger,
    check_correlated_exposure_cap,
    compute_taker_fee_rate,
)
from quant_system.prediction.slow_lp_maker import step_slow_lp_paper_engine
from quant_system.runtime_config import UserRuntimeConfig, save_runtime_config


def test_v2_ledger_real_taker_fee_gas_and_early_exit_slippage_deduction(tmp_path: Path) -> None:
    """买卖按模拟成交份额扣费，预算包含固定成本，卖出扣除滑点后支持评分回填。"""
    t0 = datetime(2026, 12, 10, 10, 0, 0, tzinfo=timezone.utc)
    lg = PredictionPaperLedger(ledger_path=tmp_path / "ledger.json", initial_capital=1000.0)

    # 压力系数下每份费用为 0.015625 美元，相当于成交额的 3.125%。
    assert abs(compute_taker_fee_rate(0.50) - 0.015625) < 1e-9

    res = lg.place_paper_bet(
        market_id="m-fee-1",
        question="Will Federal Reserve hold rates?",
        side="YES",
        entry_prob=0.50,
        calibrated_prob_side=0.65,
        stake_usd=40.0,
        extra_meta={"strategy_pillar": "DERIBIT_SURFACE", "end_date": (t0 + timedelta(hours=4)).isoformat()},
        now=t0,
    )
    assert res["ok"] is True
    pos = res["position"]
    # 总预算 40 美元，预留 0.02 美元固定成本，份额四位精度向下取整。
    expected_fee = round(77.5369 * 0.015625, 5)
    expected_net = 77.5369 * 0.50
    assert pos["shares"] == 77.5369
    assert expected_net + expected_fee + DEFAULT_POLYGON_GAS_USD <= 40.0
    assert pos["fee_usd"] == expected_fee
    assert pos["gas_usd"] == DEFAULT_POLYGON_GAS_USD
    assert pos["net_stake_usd"] == expected_net
    assert abs(pos["shares"] - round(expected_net / 0.50, 4)) < 1e-4
    # 建仓扣了费与 Gas，份额严格低于无费 40 / 0.50 = 80.0
    assert pos["shares"] < 80.0
    assert lg.state["cash_usd"] == 960.0

    # 提前平仓：传入 200 bps (2%) 真实卖盘滑点 -> 必须真实扣减 proceeds（含滑点 + 卖出费率 + Gas）
    ex = lg.close_position_early(
        market_id="m-fee-1",
        exit_prob=0.80,
        reason="AUTO_EARLY_TP",
        exit_slippage_bps=200.0,
        book_source="CLOB_L2",
        now=t0 + timedelta(hours=1),
    )
    assert ex["ok"] is True
    eff_px = 0.80 * (1.0 - 200.0 / 10000.0)
    gross = pos["shares"] * eff_px
    exit_fee = round(pos["shares"] * compute_taker_fee_rate(eff_px), 5)
    expected_proceeds = round(gross - exit_fee - DEFAULT_POLYGON_GAS_USD, 2)
    assert ex["proceeds_usd"] == expected_proceeds
    assert ex["proceeds_usd"] < round(pos["shares"] * 0.80, 2)
    closed = ex["closed"]
    assert closed["pending_brier_backfill"] is True
    assert closed["exit_fee_usd"] == exit_fee
    assert closed["exit_gas_usd"] == DEFAULT_POLYGON_GAS_USD
    assert closed["model_brier"] is None

    # 到期后回填真实结局进入 Brier 统计
    bf = lg.backfill_early_exit_brier(
        market_id="m-fee-1",
        outcome_yes_won=True,
        now=t0 + timedelta(hours=5),
    )
    assert bf["ok"] is True
    assert lg.state["settled"][0]["pending_brier_backfill"] is False
    assert lg.state["brier_score"] is not None
    assert lg.state["brier_resolved_count"] == 1


def test_arb_basket_abolishes_blind_settlement_and_enforces_locked_profit_and_fees(tmp_path: Path) -> None:
    """废除盲结印钞：无官方结果绝不加回现金记盈，仅标 PENDING_OFFICIAL_RESOLUTION；扣双边费率后 locked_profit<=0 硬拦截。"""
    t0 = datetime(2026, 12, 10, 12, 0, 0, tzinfo=timezone.utc)
    future_end = (t0 + timedelta(days=2)).isoformat()
    lg = PredictionPaperLedger(ledger_path=tmp_path / "arb_ledger.json", initial_capital=1000.0)

    # 即使无滑点，双腿各 0.495 美元也不足以覆盖模拟手续费与固定成本。
    no_edge = lg.place_paper_arb_basket(
        arb_id="arb-fee-eaten",
        arb_type="COMPLETE_SET_YES",
        title="Fee Eaten Complete Set",
        legs=[
            {"market_id": "a1", "side": "YES", "ask_price": 0.495, "end_date": future_end},
            {"market_id": "a2", "side": "YES", "ask_price": 0.495, "end_date": future_end},
        ],
        bundle_units=50.0,
        guaranteed_payout_per_unit=1.0,
        end_date=future_end,
        now=t0,
        leg_slippage_bps=0.0,
    )
    assert no_edge["ok"] is False

    # 模拟扣费后仍有正收益的对照组。
    from tests.quant_system.arb_evidence import synthetic_legs, synthetic_verdicts

    legs = synthetic_legs({"b1": .40, "b2": .45}, future_end)
    ok_res = lg.place_paper_arb_basket(
        arb_id="arb-real-1",
        arb_type="COMPLETE_SET_YES",
        title="Deep Discount Complete Set",
        legs=legs,
        bundle_units=50.0,
        guaranteed_payout_per_unit=1.0,
        end_date=future_end,
        now=t0,
        leg_slippage_bps=10.0,
    )
    assert ok_res["ok"] is True
    basket = ok_res["basket"]
    assert basket["fee_usd"] > 0.0
    assert basket["gas_usd"] == round(2 * DEFAULT_POLYGON_GAS_USD, 4)
    assert basket["locked_profit_usd"] > 0.0
    cash_after_open = lg.state["cash_usd"]
    assert cash_after_open < 1000.0

    # 3) 到期满 60 秒后未传入 official_payouts -> 绝不盲结印钞，状态转为 PENDING_OFFICIAL_RESOLUTION
    blind = lg.settle_expired_arb_baskets(now=t0 + timedelta(days=3))
    assert blind == []
    assert len(lg.state["arb_baskets"]) == 1
    assert lg.state["arb_baskets"][0]["status"] == "PENDING_OFFICIAL_RESOLUTION"
    assert lg.state["cash_usd"] == cash_after_open
    assert lg.state["realized_pnl_usd"] == 0.0
    assert lg.state["settled_arb_baskets"] == []

    # 4) 传入官方核验兑付后正式结算释放现金
    verified = lg.settle_expired_arb_baskets(
        now=t0 + timedelta(days=3, minutes=5),
        official_payouts={"arb-real-1": synthetic_verdicts(legs, t0 + timedelta(days=3, minutes=5))},
    )
    assert len(verified) == 1
    assert verified[0]["resolution_verified"] is True
    assert lg.state["arb_baskets"] == []
    assert lg.state["cash_usd"] == round(cash_after_open + 50.0, 2)
    assert lg.state["arb_realized_pnl_usd"] > 0.0


def test_ledger_cross_coin_high_beta_hard_lock_blocks_1203_btc_eth_blowup(tmp_path: Path) -> None:
    """复现 12/03 BTC NO + ETH NO 连爆场景：账本入口自动推断标的并硬锁跨币高 Beta 同向 <=6% 与全加密 <=10%。"""
    t0 = datetime(2026, 12, 3, 14, 0, 0, tzinfo=timezone.utc)
    same_day = "2026-12-03T23:59:00Z"
    lg = PredictionPaperLedger(ledger_path=tmp_path / "ledger.json", initial_capital=1000.0)

    # 1) 不显式传 underlying_symbol，仅凭题干自动识别 BTC，下单 NO $40（占用高 Beta NO 40/60）
    r_btc = lg.place_paper_bet(
        market_id="m-1203-btc",
        question="Will Bitcoin reach $100,000 today?",
        side="NO",
        entry_prob=0.60,
        calibrated_prob_side=0.72,
        stake_usd=40.0,
        extra_meta={"end_date": same_day, "strategy_pillar": "DERIBIT_SURFACE"},
        now=t0,
    )
    assert r_btc["ok"] is True
    assert r_btc["position"]["underlying_symbol"] == "BTC"
    assert r_btc["position"]["stake_usd"] == 40.0

    # 2) 同日尝试 ETH NO $40（请求合计 $80 > 6% 净值 $60）-> 被跨币高 Beta 硬锁截断至剩余预算（<= $20）
    r_eth = lg.place_paper_bet(
        market_id="m-1203-eth",
        question="Will Ethereum reach $4,000 today?",
        side="NO",
        entry_prob=0.58,
        calibrated_prob_side=0.70,
        stake_usd=40.0,
        extra_meta={"end_date": same_day, "strategy_pillar": "DERIBIT_SURFACE"},
        now=t0 + timedelta(seconds=20),
    )
    assert r_eth["ok"] is True
    assert r_eth["position"]["underlying_symbol"] == "ETH"
    total_no_beta = sum(float(p["stake_usd"]) for p in lg.state["positions"] if p["side"] == "NO")
    assert total_no_beta <= 60.0 + 1e-6, f"跨币高 Beta 同向净敞口绝不可超过 6% NAV ($60)，实际={total_no_beta}"

    # 3) 高 Beta 同向 NO 已打满 6%，继续加 SOL NO $20 -> 账本直接硬拒！
    r_sol = lg.place_paper_bet(
        market_id="m-1203-sol",
        question="Will Solana stay below $250 today?",
        side="NO",
        entry_prob=0.55,
        calibrated_prob_side=0.68,
        stake_usd=20.0,
        extra_meta={"end_date": same_day, "strategy_pillar": "DERIBIT_SURFACE"},
        now=t0 + timedelta(seconds=25),
    )
    assert r_sol["ok"] is False
    assert "CORRELATED_CRYPTO_BETA_SAME_SIDE_CAP" in r_sol["reason"]

    # 4) 反向对冲开仓 SOL YES $40（全加密总敞口达到 $60 + $40 = $100 = 10% 上限）后，再开 XRP YES 必须被全加密总上限硬拒！
    r_sol_yes = lg.place_paper_bet(
        market_id="m-1203-sol-yes",
        question="Will Solana reach $300 next week?",
        side="YES",
        entry_prob=0.45,
        calibrated_prob_side=0.58,
        stake_usd=40.0,
        extra_meta={"end_date": "2026-12-12T23:59:00Z", "strategy_pillar": "DERIBIT_SURFACE"},
        now=t0 + timedelta(seconds=30),
    )
    assert r_sol_yes["ok"] is True

    r_xrp = lg.place_paper_bet(
        market_id="m-1203-xrp-yes",
        question="Will XRP reach $3 next week?",
        side="YES",
        entry_prob=0.45,
        calibrated_prob_side=0.58,
        stake_usd=20.0,
        extra_meta={"end_date": "2026-12-12T23:59:00Z", "strategy_pillar": "DERIBIT_SURFACE"},
        now=t0 + timedelta(seconds=35),
    )
    assert r_xrp["ok"] is False
    assert "CORRELATED_CRYPTO_TOTAL_CAP" in r_xrp["reason"]

    # 直接单元测试 check_correlated_exposure_cap 对 BTCUSDT 等带后缀符号的归一化
    chk = check_correlated_exposure_cap(
        lg.state["positions"],
        underlying_symbol="XRPUSDT",
        end_date=same_day,
        side="NO",
        stake_usd=15.0,
        initial_capital=1000.0,
    )
    assert chk["ok"] is False


def test_archive_and_start_v2_clean_ledger_and_concurrent_filelock(tmp_path: Path) -> None:
    """验证 archive_and_start_v2_clean_ledger 归档、清 .tmp、写 V2 纯净账本，及并发 FileLock 无残留。"""
    t0 = datetime(2026, 12, 11, 8, 30, 0, tzinfo=timezone.utc)
    lg_path = tmp_path / "prediction_paper_ledger.json"
    lg = PredictionPaperLedger(ledger_path=lg_path, initial_capital=1000.0)
    lg.place_paper_bet(
        market_id="legacy-1",
        question="Will inflation cool?",
        side="YES",
        entry_prob=0.55,
        calibrated_prob_side=0.70,
        stake_usd=25.0,
        now=t0,
    )
    # 制造残留 .tmp 文件
    stale_tmp1 = tmp_path / ".prediction_paper_ledger-deadbeef.tmp"
    stale_tmp2 = tmp_path / ".prediction_paper_ledger-12345678.tmp"
    stale_tmp1.write_text("stale", encoding="utf-8")
    stale_tmp2.write_text("stale", encoding="utf-8")

    res = archive_and_start_v2_clean_ledger(
        lg_path,
        initial_capital_usd=1500.0,
        reason="v2_deribit_clean",
        now=t0 + timedelta(minutes=5),
    )
    assert res["ok"] is True
    assert res["cleaned_tmp_count"] == 2
    assert not stale_tmp1.exists() and not stale_tmp2.exists()
    archive_file = Path(res["archive_path"])
    assert archive_file.is_file()
    assert archive_file.parent == tmp_path / "archive"
    assert archive_file.name.startswith("prediction_paper_ledger_v1_pre_clean_")
    archived_doc = json.loads(archive_file.read_text(encoding="utf-8"))
    assert len(archived_doc["positions"]) == 1

    fresh_doc = json.loads(lg_path.read_text(encoding="utf-8"))
    assert fresh_doc["schema_version"] == 2
    assert fresh_doc["cohort"] == "v2_deribit_clean"
    assert fresh_doc["initial_capital_usd"] == 1500.0
    assert fresh_doc["cash_usd"] == 1500.0
    assert fresh_doc["positions"] == []
    assert fresh_doc["settled"] == []

    # 多线程并发读写验证全链路 FileLock 不报错且零 .tmp 残留
    def _worker(idx: int) -> bool:
        w_lg = PredictionPaperLedger(ledger_path=lg_path, initial_capital=1500.0)
        out = w_lg.place_paper_bet(
            market_id=f"m-macro-{idx}",
            question=f"Will central bank #{idx} cut rates?",
            side="YES",
            entry_prob=0.50,
            calibrated_prob_side=0.65,
            stake_usd=10.0,
            now=t0 + timedelta(minutes=10 + idx),
        )
        return bool(out.get("ok"))

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(_worker, range(6)))
    assert all(results)
    assert list(tmp_path.glob(".*.tmp")) == []


def test_auto_runner_reentrancy_lock_sell_slippage_focus_and_barrier_l2(tmp_path: Path, monkeypatch) -> None:
    """验证 run_once 非阻塞重入锁、Early Exit 卖盘吃档真实滑点、聚焦 Deribit 主线与障碍 L2 同步录制。"""
    t0 = datetime(2026, 12, 12, 12, 0, 0, tzinfo=timezone.utc)
    cfg_path = tmp_path / "rt.json"
    ledger_path = tmp_path / "ledger.json"
    status_path = tmp_path / "status.json"
    scan_path = tmp_path / "scan.json"
    snap_dir = tmp_path / "l2_snaps"

    save_runtime_config(
        UserRuntimeConfig(
            prediction_auto_enabled=True,
            prediction_alpha_mode="route_a_multi_alpha",
            prediction_early_tp_prob=0.92,
            prediction_require_clob_l2=True,
            prediction_short_shadow_only=True,
        ),
        cfg_path,
    )

    # 先放入一笔持仓用于测试 Early TP 真实卖盘吃档滑点
    lg = PredictionPaperLedger(ledger_path=ledger_path, initial_capital=1000.0)
    bet = lg.place_paper_bet(
        market_id="m-tp-slip",
        question="Will Fed hold rates in Jan?",
        side="YES",
        entry_prob=0.50,
        calibrated_prob_side=0.68,
        stake_usd=40.0,
        extra_meta={"clob_token_yes": "tok-tp-yes", "strategy_pillar": "DERIBIT_SURFACE",
                    "condition_id": "cond-tp", "venue": "polymarket", "end_date": (t0 + timedelta(hours=1)).isoformat()},
        now=t0 - timedelta(hours=1),
    )
    assert bet["ok"] is True

    # 两档吃完仍能达到 0.92 的止盈门槛，同时保留明显的吃档滑点。
    class _StubClient:
        def fetch_clob_book(self, token_id: str, *, timeout: float | None = None) -> dict[str, Any]:
            assert token_id == "tok-tp-yes"
            return {
                "token_id": token_id,
                "market": "cond-tp", "book_verified": True,
                "book_ts": t0.timestamp() - 1, "book_received_ts": t0.timestamp(),
                "best_bid": 0.97,
                "best_ask": 0.98,
                "bid_depth_usd": 203.4,
                "bids": [
                    {"price": 0.97, "size": 20.0},
                    {"price": 0.92, "size": 200.0},
                ],
                "asks": [{"price": 0.98, "size": 100.0}],
                "book_source": "CLOB_L2",
            }

    entered_scan = threading.Event()
    allow_finish = threading.Event()
    barrier_calls: list[list[dict[str, Any]]] = []

    import quant_system.prediction.auto_runner as ar_mod

    def _mock_scan(**kwargs: Any) -> dict[str, Any]:
        entered_scan.set()
        allow_finish.wait(timeout=3.0)
        return {
            "rows": [
                {
                    "market_id": "m-barrier-1",
                    "question": "Will Bitcoin reach $120,000?",
                    "is_crypto_short": False,
                    "payoff_type": "ONE_TOUCH",
                    "strike_usd": 120000.0,
                    "book_source": "CLOB_L2",
                    "clob_bids_yes": [{"price": 0.42, "size": 250.0}],
                    "clob_asks_yes": [{"price": 0.44, "size": 220.0}],
                    "action": "BET_YES",
                    "strategy_pillar": "PRISM_MIND_AUTO",
                    "model_source": "MARKET_BASELINE_NO_LLM",
                }
            ],
            "clob_l2_count": 1,
            "auto_settled": [],
            "clob_health": {"ok": True, "status": "CLOB_ONLINE"},
        }

    monkeypatch.setattr(ar_mod, "scan_prediction_opportunities", _mock_scan)
    monkeypatch.setattr(
        ar_mod._l2_rec_mod,
        "record_barrier_l2_snapshots",
        lambda rows, **kwargs: (barrier_calls.append(list(rows)), {"ok": True, "recorded": len(rows)})[1],
        raising=False,
    )

    runner = PredictionAutoRunner(
        runtime_config_path=cfg_path,
        scan_path=scan_path,
        ledger_path=ledger_path,
        status_path=status_path,
        snapshots_dir=snap_dir,
        client=_StubClient(),  # type: ignore[arg-type]
    )

    holder: dict[str, Any] = {}

    def _run1() -> None:
        holder["res1"] = runner.run_once(now=t0)

    th = threading.Thread(target=_run1)
    th.start()
    assert entered_scan.wait(timeout=2.0)

    # 并发重入必须非阻塞跳过
    res_reenter = runner.run_once(now=t0)
    assert res_reenter["ok"] is False
    assert res_reenter["skipped"] is True
    assert res_reenter["reason"] == "RUN_ONCE_ALREADY_IN_PROGRESS"

    allow_finish.set()
    th.join(timeout=3.0)

    res1 = holder["res1"]
    assert res1["ok"] is True
    assert res1["primary_focus_pillar"] == "DERIBIT_SURFACE"
    assert res1["entries"] == []  # route_a 默认禁止 5m/15m 与离线 PRISM_MIND_AUTO 自动下单
    assert len(barrier_calls) == 1
    assert barrier_calls[0][0]["market_id"] == "m-barrier-1"

    # 验证 Early TP 真实吃档滑点已传入 close_position_early 并扣减回款
    assert len(res1["early_exits"]) == 1
    ex_item = res1["early_exits"][0]
    assert ex_item["exit_slippage_bps"] > 300.0
    reloaded = PredictionPaperLedger(ledger_path=ledger_path).state
    assert reloaded["positions"] == []
    assert reloaded["settled"][0]["exit_slippage_bps"] > 300.0
    assert 0.92 <= reloaded["settled"][0]["effective_exit_prob"] < 0.95


def test_autopilot_arb_and_tail_carry_readonly_and_deribit_barrier_l2(tmp_path: Path, monkeypatch) -> None:
    """验证 Autopilot 组合套利与 tail_carry 严格只读不写账本，且 Deribit 扫描触发障碍 L2 录制。"""
    cfg_path = tmp_path / "rt.json"
    ledger_path = tmp_path / "ledger.json"
    save_runtime_config(
        UserRuntimeConfig(
            venue="binance",
            prediction_auto_enabled=True,
            prediction_alpha_mode="route_a_multi_alpha",
        ),
        cfg_path,
    )

    import quant_system.prediction.combinatorial_arb as arb_mod
    import quant_system.prediction.deribit_options_pricer as der_mod
    import quant_system.prediction.l2_tick_recorder as l2_mod
    import quant_system.prediction.tail_carry as tc_mod

    monkeypatch.setattr(
        arb_mod,
        "scan_combinatorial_arbitrage",
        lambda **kwargs: {
            "ok": True,
            "events_scanned": 5,
            "clob_books_loaded": 10,
            "opportunities": [{
                "arb_id": "arb-ro-1",
                "arb_type": "COMPLETE_SET_YES",
                "title": "Read Only Arb",
                "executable": True,
                "all_legs_clob_verified": True,
                "cost_per_unit": 0.80,
                "capacity_usd": 200.0,
                "guaranteed_payout_per_unit": 1.0,
                "legs": [
                    {"market_id": "x1", "side": "YES", "ask_price": 0.40},
                    {"market_id": "x2", "side": "YES", "ask_price": 0.40},
                ],
            }],
        },
    )
    monkeypatch.setattr(
        tc_mod,
        "scan_tail_carry_opportunities",
        lambda **kwargs: {
            "ok": True,
            "scanned_count": 3,
            "qualified_count": 1,
            "executable_count": 1,
            "rows": [{"market_id": "tc-ro-1", "executable": True}],
        },
    )

    def _forbid_tail_exec(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("Autopilot tail_carry must be read-only and never call execute_tail_carry_paper_entries!")

    monkeypatch.setattr(tc_mod, "execute_tail_carry_paper_entries", _forbid_tail_exec)

    barrier_rec_calls: list[dict[str, Any]] = []
    monkeypatch.setattr(
        l2_mod,
        "record_barrier_l2_snapshots",
        lambda rows, **kwargs: (barrier_rec_calls.append({"rows": list(rows), "kwargs": kwargs}), {"ok": True, "recorded": len(rows)})[1],
        raising=False,
    )
    monkeypatch.setattr(
        der_mod,
        "scan_deribit_crypto_strike_opportunities",
        lambda **kwargs: {
            "ok": True,
            "matched_count": 1,
            "actionable_count": 0,
            "surfaces": {"BTC": {"vrp_ratio": 1.12}},
            "rows": [{"market_id": "der-b1", "underlying_symbol": "BTC", "book_source": "CLOB_L2"}],
        },
    )
    monkeypatch.setattr(der_mod, "execute_deribit_surface_paper_entries", lambda *a, **kw: [])

    orch = AutopilotOrchestrator(
        runtime_config_path=cfg_path,
        pred_ledger_path=ledger_path,
        pred_arb_path=tmp_path / "arb.json",
        pred_tail_carry_path=tmp_path / "tc.json",
        pred_deribit_path=tmp_path / "deribit.json",
        auto_register_defaults=False,
    )

    res_arb = orch._job_pred_arb_radar()
    assert res_arb["ok"] is True
    assert res_arb["payload"]["observe_only"] is True
    assert res_arb["payload"]["auto_built"] == 0
    assert not ledger_path.exists()

    res_tc = orch._job_pred_tail_carry()
    assert res_tc["ok"] is True
    assert res_tc["payload"]["observe_only"] is True
    assert res_tc["payload"]["auto_placed"] == []
    assert not ledger_path.exists()

    res_der = orch._job_pred_deribit_surface()
    assert res_der["ok"] is True
    assert res_der["payload"]["barrier_l2_recorded"] == 1
    assert len(barrier_rec_calls) == 1
    assert barrier_rec_calls[0]["rows"][0]["market_id"] == "der-b1"


def test_slow_lp_maker_rewards_min_size_dynamic_tick_and_shadow_flag(tmp_path: Path) -> None:
    """验证 Slow LP 强制校验 rewards_min_size、动态读取 tick_size 及 shadow_estimate_only=True 标注。"""
    from tests.quant_system.test_slow_lp_evidence import lp_books

    t0 = datetime(2026, 12, 12, 12, 0, 0, tzinfo=timezone.utc)
    mkts = [
        {
            "id": "slow-minsz",
            "conditionId": "condition",
            "outcomes": ["Yes", "No"],
            "question": "Will CPI print below 2.5%?",
            "endDate": (t0 + timedelta(days=20)).isoformat(),
            "liquidityNum": 80_000.0,
            "outcomePrices": '["0.50","0.50"]',
            "clobTokenIds": '["tok-s1-y","tok-s1-n"]',
            "rewardsMaxSpread": 3.5,
            "rewardsMinSize": 100.0,  # quote_notional=25 / 0.50 = 50 shares < 100 -> 必须拿 0 奖励！
            "orderPriceMinTickSize": 0.001,
            "clobRewards": [{"rewardsDailyRate": 500.0}],
        }
    ]
    sp = tmp_path / "slow_lp.json"

    def books(sec):
        return lp_books("tok-s1-y", t0 + timedelta(seconds=sec), .495, .505, tick_size=.001)

    r1 = step_slow_lp_paper_engine(
        quote_notional_usd=25.0,
        raw_markets_override=mkts,
        clob_books_override=books(0),
        state_path=sp,
        now=t0,
    )
    assert r1["shadow_estimate_only"] is True
    q1 = r1["active_quotes"][0]
    assert q1["tick_size"] == 0.001
    assert q1["rewards_min_size"] == 100.0
    assert q1["rewards_eligible"] is False
    assert q1["shadow_estimate_only"] is True

    # 下一轮 60s 后：因 50 shares < rewards_min_size(100)，模拟奖励必须恒为 0.0
    r2 = step_slow_lp_paper_engine(
        quote_notional_usd=25.0,
        raw_markets_override=mkts,
        clob_books_override=books(60),
        state_path=sp,
        now=t0 + timedelta(seconds=60),
    )
    assert r2["lp_rewards_accrued_usd"] == 0.0
    assert r2["shadow_estimate_only"] is True

    # 将 quote_notional 提高到 $60 (120 shares >= 100) 后，挂一轮再过 60s -> 满足门槛开始计入保守模拟奖励
    r3 = step_slow_lp_paper_engine(
        quote_notional_usd=60.0,
        raw_markets_override=mkts,
        clob_books_override=books(120),
        state_path=sp,
        now=t0 + timedelta(seconds=120),
    )
    assert r3["active_quotes"][0]["rewards_eligible"] is True
    r4 = step_slow_lp_paper_engine(
        quote_notional_usd=60.0,
        raw_markets_override=mkts,
        clob_books_override=books(180),
        state_path=sp,
        now=t0 + timedelta(seconds=180),
    )
    assert r4["lp_rewards_accrued_usd"] > 0.0


def test_dual_ws_feed_pong_timeout_reconnect_clear_books_crossed_and_debounce(monkeypatch) -> None:
    """验证交叉盘口拦截、旧资产内存清理、PONG 超时强制断线重连清 _books 及资产轮换防抖。"""
    monkeypatch.setattr("quant_system.net.market_proxy.read_pin", lambda: "http://127.0.0.1:18765")
    # 1) 交叉盘口拦截 (book / price_change / best_bid_ask)
    books: dict[str, ClobTokenBookState] = {}
    upd_ok = parse_polymarket_ws_message(
        {"event_type": "book", "asset_id": "a1", "bids": [{"price": "0.48", "size": "100"}], "asks": [{"price": "0.52", "size": "100"}]},
        books,
        now_ms=1000.0,
    )
    assert upd_ok == 1
    assert books["a1"].snapshot()["crossed"] is False

    # 交叉快照 best_bid(0.55) >= best_ask(0.52) -> 必须拦截并清零
    upd_cross = parse_polymarket_ws_message(
        {"event_type": "book", "asset_id": "a1", "bids": [{"price": "0.55", "size": "50"}], "asks": [{"price": "0.52", "size": "50"}]},
        books,
        now_ms=1100.0,
    )
    assert upd_cross == 0
    snap_c = books["a1"].snapshot()
    assert snap_c["crossed"] is True
    assert snap_c["best_bid"] == 0.0 and snap_c["best_ask"] == 0.0
    assert snap_c["crossed_reject_count"] >= 1

    # best_bid_ask 交叉事件同样拦截
    upd_bba_cross = parse_polymarket_ws_message(
        {"event_type": "best_bid_ask", "asset_id": "a1", "best_bid": "0.60", "best_ask": "0.60"},
        books,
        now_ms=1200.0,
    )
    assert upd_bba_cross == 0
    assert books["a1"].snapshot()["crossed"] is True

    # 2) update_clob_assets 淘汰旧资产清理内存
    feed = DualWebSocketFeed(ping_interval_sec=0.08, pong_timeout_sec=0.35, asset_debounce_sec=0.18)
    feed._books["stale-asset"] = ClobTokenBookState(asset_id="stale-asset", best_bid=0.45, best_ask=0.55)
    feed._books["keep-asset"] = ClobTokenBookState(asset_id="keep-asset", best_bid=0.45, best_ask=0.55)
    feed.update_clob_assets(["keep-asset"])
    assert "stale-asset" not in feed._books
    assert "keep-asset" in feed._books

    # 3) 离线模拟 websockets.connect：验证无 PONG 超过 pong_timeout_sec 强制断线重连并清空 _books，且资产轮换受防抖保护
    connect_calls: list[int] = []
    sent_frames: list[str] = []

    class _FakeWS:
        def __init__(self, conn_idx: int) -> None:
            self.conn_idx = conn_idx
            self._emitted_book = False

        async def __aenter__(self) -> _FakeWS:
            return self

        async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
            return False

        async def send(self, msg: str) -> None:
            sent_frames.append(str(msg))

        async def recv(self) -> str:
            if self.conn_idx == 1 and not self._emitted_book:
                self._emitted_book = True
                return json.dumps({
                    "event_type": "book",
                    "asset_id": "keep-asset",
                    "bids": [{"price": "0.49", "size": "100"}],
                    "asks": [{"price": "0.51", "size": "100"}],
                })
            if self.conn_idx >= 2:
                # 重连成功后立即正常回 PONG 并优雅停止，杜绝 Windows 高负载下 timer jitter 竞态
                await asyncio.sleep(0)
                feed.stop()
                return "PONG"
            # 第一次连接在发完首帧后彻底静默（模拟半开死链），触发 pong_timeout_sec 强制断线重连
            await asyncio.sleep(5.0)
            return "PONG"

    import websockets

    def _fake_connect(*args: Any, **kwargs: Any) -> _FakeWS:
        connect_calls.append(len(connect_calls) + 1)
        return _FakeWS(len(connect_calls))

    monkeypatch.setattr(websockets, "connect", _fake_connect)

    async def _run_test() -> None:
        await asyncio.wait_for(feed._polymarket_worker(), timeout=3.0)

    asyncio.run(_run_test())

    assert len(connect_calls) >= 2, "PONG 超时必须触发强制断线重连"
    assert "PING" in sent_frames
    snap = feed.snapshot()
    assert snap["clob_reconnect_count"] >= 1
    assert snap["clob_pong_count"] >= 1
    assert snap["books"] == {}, "断线重连后必须清空旧 _books 防止僵尸盘口残留"
    assert time.monotonic() >= feed._assets_changed_mono

    # 4) 验证资产变更防抖：防抖窗口内连续变更不会立刻触发重连风暴，窗口到期后合并为单次重订阅
    feed_db = DualWebSocketFeed(ping_interval_sec=5.0, pong_timeout_sec=5.0, asset_debounce_sec=0.16)
    feed_db.update_clob_assets(["tok-a"])
    db_conns: list[list[str]] = []

    class _DebounceWS:
        def __init__(self, idx: int) -> None:
            self.idx = idx
            self._mutated = False

        async def __aenter__(self) -> _DebounceWS:
            return self

        async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
            return False

        async def send(self, msg: str) -> None:
            if msg.startswith("{"):
                db_conns.append(list(json.loads(msg).get("assets_ids") or []))

        async def recv(self) -> str:
            if self.idx == 1 and not self._mutated:
                self._mutated = True
                # 连续快速更新资产集合，防抖窗口内被合并为最终态 tok-c
                await asyncio.sleep(0.02)
                feed_db.update_clob_assets(["tok-b"])
                await asyncio.sleep(0.02)
                feed_db.update_clob_assets(["tok-c"])
                await asyncio.sleep(0.22)
                return "PONG"
            if self.idx >= 2:
                await asyncio.sleep(0)
                feed_db.stop()
                return "PONG"
            await asyncio.sleep(0.05)
            return "PONG"

    db_idx = [0]

    def _fake_db_connect(*args: Any, **kwargs: Any) -> _DebounceWS:
        db_idx[0] += 1
        return _DebounceWS(db_idx[0])

    monkeypatch.setattr(websockets, "connect", _fake_db_connect)
    asyncio.run(asyncio.wait_for(feed_db._polymarket_worker(), timeout=3.0))
    # 合并后直接从 tok-a 重订阅至最终态 tok-c，绝不中间为 tok-b 单独重连
    assert db_conns == [["tok-a"], ["tok-c"]]
