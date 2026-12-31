"""PrismPredict v3.0 抗连败风控、在线温度校准、全腿 CLOB 套利铁闸与全站 AutopilotOrchestrator 专项测试。"""

from __future__ import annotations

import json
import threading
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from tests.quant_system.prediction_evidence import official_evidence, short_proof
from quant_system.dashboard.autopilot_orchestrator import AutopilotOrchestrator
from quant_system.dashboard.server import create_server
from quant_system.prediction.auto_runner import (
    PredictionAutoRunner,
    compute_loss_streak_guard,
)
from quant_system.prediction.calibration_engine import fit_online_temperature_and_pooling
from quant_system.prediction.combinatorial_arb import scan_combinatorial_arbitrage
from quant_system.prediction.crypto_short_pricer import (
    apply_online_bayesian_calibration,
    compute_cross_asset_breadth,
)
from quant_system.prediction.prediction_ledger import PredictionPaperLedger
from quant_system.prediction.superforecaster import evaluate_three_judge_jury
from quant_system.runtime_config import UserRuntimeConfig, save_runtime_config


def test_four_judge_breadth_resonance_and_shock_guard() -> None:
    """4-Judge Jury 必须在龙头 BTC 急反向与山寨单飞时拦截，且在剧烈插针初期抬升置信度门槛。"""
    # 1) BTC 龙头 1m 急跌 -0.09% 时，拦截 SOL 追买 YES
    breadth_btc_down = {
        "symbols_count": 4,
        "up_1m_count": 1,
        "down_1m_count": 3,
        "breadth_up_ratio": 0.25,
        "breadth_down_ratio": 0.75,
        "btc_ret_1m_pct": -0.09,
        "btc_ret_3m_pct": -0.15,
        "shock_count": 0,
    }
    v_conflict = evaluate_three_judge_jury(
        side="YES",
        calibrated_prob_side=0.84,
        market_prob_side=0.72,
        entry_prob=0.73,
        net_edge_pct=10.5,
        min_edge_pct=3.5,
        z_price=1.05,
        ret_1m_pct=0.05,
        ret_3m_pct=0.10,
        window_started=True,
        symbol="SOLUSDT",
        cross_breadth=breadth_btc_down,
    )
    assert v_conflict["passed"] is False
    assert v_conflict["max_score"] == 4
    assert v_conflict["block_code"] == "BTC_LEADER_CONFLICT"

    # 2) BTC 轻微震荡但跨币广度 25% 孤军奋战：拦截 XRP 弱偏离单飞
    breadth_split = {
        "symbols_count": 4,
        "up_1m_count": 1,
        "down_1m_count": 3,
        "breadth_up_ratio": 0.25,
        "breadth_down_ratio": 0.75,
        "btc_ret_1m_pct": -0.01,
        "btc_ret_3m_pct": 0.0,
        "shock_count": 0,
    }
    v_split = evaluate_three_judge_jury(
        side="YES",
        calibrated_prob_side=0.82,
        market_prob_side=0.72,
        entry_prob=0.73,
        net_edge_pct=8.5,
        min_edge_pct=3.5,
        z_price=0.95,
        ret_1m_pct=0.04,
        ret_3m_pct=0.08,
        window_started=True,
        symbol="XRPUSDT",
        cross_breadth=breadth_split,
    )
    assert v_split["passed"] is False
    assert v_split["block_code"] == "BREADTH_DIVERGENCE"

    # 3) 4 币全面共振且平稳态：4/4 放行
    breadth_bull = {
        "symbols_count": 4,
        "up_1m_count": 4,
        "down_1m_count": 0,
        "breadth_up_ratio": 1.0,
        "breadth_down_ratio": 0.0,
        "btc_ret_1m_pct": 0.08,
        "btc_ret_3m_pct": 0.16,
        "shock_count": 0,
    }
    v_pass = evaluate_three_judge_jury(
        side="YES",
        calibrated_prob_side=0.84,
        market_prob_side=0.72,
        entry_prob=0.73,
        net_edge_pct=10.5,
        min_edge_pct=3.5,
        z_price=1.05,
        ret_1m_pct=0.05,
        ret_3m_pct=0.10,
        window_started=True,
        symbol="SOLUSDT",
        cross_breadth=breadth_bull,
    )
    assert v_pass["passed"] is True
    assert v_pass["score"] == 4

    # 4) 剧烈插针初期（JUMP_FAT_TAIL + tau=200s）：79% 不足以放行，触发 SHOCK_GUARD
    v_shock = evaluate_three_judge_jury(
        side="YES",
        calibrated_prob_side=0.79,
        market_prob_side=0.70,
        entry_prob=0.71,
        net_edge_pct=7.5,
        min_edge_pct=3.5,
        z_price=0.85,
        ret_1m_pct=0.04,
        ret_3m_pct=0.10,
        window_started=True,
        seconds_to_expiry=200,
        symbol="BTCUSDT",
        jump_regime="JUMP_FAT_TAIL",
        cross_breadth=breadth_bull,
    )
    assert v_shock["passed"] is False
    assert v_shock["block_code"] == "SHOCK_GUARD"


def test_online_bayesian_temperature_calibration_reduces_overconfidence() -> None:
    """在线 Log-Odds + 温度缩放必须自动压缩过度自信样本并使 Brier 低于原始模型。"""
    # 构造 40 笔模型过度自信样本（模型报 85%，市场报 75%，实际 75% 胜）
    settled = []
    for i in range(40):
        won = (i % 4) != 0  # 30/40 = 75% 胜
        y = 1.0 if won else 0.0
        settled.append({
            "calibrated_prob_side": 0.86,
            "entry_prob": 0.75,
            "expiry_outcome_won": won,
            "outcome_won": won,
            "model_brier": round((0.86 - y) ** 2, 4),
            "market_brier": round((0.75 - y) ** 2, 4),
            "pnl_usd": 12.0 if won else -30.0,
        })
    assert not fit_online_temperature_and_pooling({"settled": settled})["fitted"]
    start = datetime(2024, 1, 1, tzinfo=timezone.utc)
    for i, row in enumerate(settled):
        row.update(official_evidence(i, start + timedelta(minutes=i), pillar="LEGACY_5M", won=row["outcome_won"], price=.76))
        row["mid_market_prob_side"] = 0.75
    fit = fit_online_temperature_and_pooling({"settled": settled})
    assert fit["fitted"] is True
    assert fit["calibrated_brier"] < fit["raw_brier"]
    # 验证压缩后概率严格比原始 0.86 更贴近真实 0.75，且绝不倒挂跌破市场价导致顺势死锁
    p_cal = apply_online_bayesian_calibration(
        0.86,
        0.75,
        temperature=fit["temperature"],
        pool_weight=fit["pool_weight"],
    )
    assert 0.75 < p_cal < 0.84
    p_strong = apply_online_bayesian_calibration(0.92, 0.78, temperature=1.25, pool_weight=0.65)
    assert p_strong >= 0.83  # 强顺势单在逆向选择收缩下仍保留充足净 Edge，绝不被过温压死


def test_hawkes_loss_streak_cooldown_and_half_size_probe_recovery() -> None:
    """连输 2 笔立即进入 10 分钟 Hawkes 冷静期；期满后按 0.5x 半仓试探，赢 1 笔立刻恢复 1.0x。"""
    t0 = datetime(2026, 12, 1, 13, 15, 0, tzinfo=timezone.utc)
    st_2loss = {
        "settled": [
            {"pnl_usd": -25.0, "settled_utc": (t0 - timedelta(seconds=30)).isoformat(timespec="seconds")},
            {"pnl_usd": -25.0, "settled_utc": t0.isoformat(timespec="seconds")},
        ]
    }
    # 1 分钟后：仍在 10 分钟冷静期内
    g_in = compute_loss_streak_guard(st_2loss, now=t0 + timedelta(minutes=1), init_cap=1000.0, cooldown_sec=600)
    assert g_in["in_cooldown"] is True
    assert g_in["consecutive_losses"] == 2
    assert g_in["cooldown_remaining_sec"] > 500

    # 11 分钟后：冷静期已过，进入 0.5x 半仓试探期
    g_probe = compute_loss_streak_guard(st_2loss, now=t0 + timedelta(minutes=11), init_cap=1000.0, cooldown_sec=600)
    assert g_probe["in_cooldown"] is False
    assert g_probe["probe_scale_mult"] == 0.5

    # 录得 1 笔新盈利后：满血恢复 1.0x
    st_recovered = {
        "settled": st_2loss["settled"] + [
            {"pnl_usd": 12.5, "settled_utc": (t0 + timedelta(minutes=13)).isoformat(timespec="seconds")},
        ]
    }
    g_ok = compute_loss_streak_guard(st_recovered, now=t0 + timedelta(minutes=14), init_cap=1000.0, cooldown_sec=600)
    assert g_ok["in_cooldown"] is False
    assert g_ok["consecutive_losses"] == 0
    assert g_ok["probe_scale_mult"] == 1.0


def _entry_depth(row, when, monkeypatch):
    from quant_system.prediction import prediction_ledger

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return when.astimezone(tz)

    monkeypatch.setattr(prediction_ledger, "datetime", Clock)
    start = datetime.fromisoformat(row["end_date"].replace("Z", "+00:00")) - timedelta(seconds=row["short_interval_sec"])
    proof = dict(book_verified=True, book_ts=when.timestamp()-1, book_received_ts=when.timestamp())
    ask, bid = row["entry_price_prob"], row["clob_best_bid_yes"]
    row.update(**short_proof(when), **proof, event_id="event-" + row["market_id"],
               event_start_utc=start.isoformat(), clob_token_no="no-" + row["market_id"], clob_best_ask_yes=ask)
    row["clob_book_yes"] = {
        **proof, "token_id": row["clob_token_yes"], "market": row["condition_id"],
        "book_source": "CLOB_L2", "best_bid": bid, "best_ask": ask,
        "asks": [{"price": ask, "size": 500}], "bids": [{"price": bid, "size": 500}],
    }


def _exit_depth(row, when):
    """模拟同一合约在本拍收齐的买盘。买一较薄时须计算第二档滑点。"""
    px = row["clob_best_bid_yes"]
    top = min(100.0, row["clob_bid_depth_yes_usd"] / px)
    row["clob_book_yes"] = {
        "token_id": row["clob_token_yes"], "market": row["condition_id"], "book_verified": True,
        "book_ts": when.timestamp() - 1, "book_received_ts": when.timestamp(),
        "book_source": "CLOB_L2", "best_bid": px, "best_ask": px + 0.01,
        "asks": [{"price": px + .01, "size": 200.}],
        "bids": [{"price": px, "size": top}, {"price": px - 0.01, "size": 100.0}],
    }


def test_beta_cluster_cap_and_mid_ev_stop_loss_in_auto_runner(tmp_path: Path, monkeypatch) -> None:
    """同到期窗同方向最多开 1 笔龙头仓（杜绝同秒 3-5 连爆），且反转穿透开盘线时盘中 EV 止损截断亏损。"""
    cfg_path = tmp_path / "cfg.json"
    save_runtime_config(
        UserRuntimeConfig(
            venue="binance",
            prediction_auto_enabled=True,
            prediction_auto_max_open=4,
            prediction_auto_min_edge_pct=2.0,
            prediction_require_clob_l2=True,
            prediction_strategy_profile="sniper_85",
            prediction_alpha_mode="legacy_5m_twap",
            prediction_allow_mid_sl=True,
        ),
        cfg_path,
    )
    ledger_path = tmp_path / "pred_ledger.json"
    scan_path = tmp_path / "pred_scan.json"
    status_path = tmp_path / "pred_auto_status.json"
    t_now = datetime(2026, 12, 1, 14, 2, 30, tzinfo=timezone.utc)
    end_5m = (t_now + timedelta(seconds=150)).isoformat(timespec="seconds")
    end_15m = (t_now + timedelta(seconds=750)).isoformat(timespec="seconds")

    def _mk_row(mid: str, sym: str, end_iso: str, edge: float, z: float, iv: int = 300) -> dict[str, Any]:
        return {
            "market_id": mid,
            "venue": "polymarket", "condition_id": "cond-" + mid, "clob_token_yes": "yes-" + mid,
            "question_zh": f"【{iv//60}分钟涨跌】{sym}",
            "is_crypto_short": True,
            "window_started": True,
            "underlying_symbol": sym,
            "short_interval_sec": iv,
            "event_start_utc": (t_now - timedelta(seconds=150)).isoformat(timespec="seconds"),
            "end_date": end_iso,
            "seconds_to_expiry": 150 if iv == 300 else 750,
            "action": "BET_YES",
            "book_source": "CLOB_L2",
            "clob_depth_ok": True,
            "entry_slippage_bps": 25.0,
            "entry_price_prob": 0.72,
            "market_prob_yes": 0.70,
            "market_prob_no": 0.30,
            "raw_model_prob_yes": 0.89,
            "raw_model_prob_no": 0.11,
            "calibrated_prob_yes": 0.85,
            "calibrated_prob_no": 0.15,
            "net_edge_pct": edge,
            "z_price": z,
            "suggested_stake_usd": 40.0,
            "clob_best_bid_yes": 0.68,
            "clob_bid_depth_yes_usd": 400.0,
            "jury_verdict": {"passed": True, "min_edge_required_pct": 1.5},
        }

    # 同一 5m 窗口给出 BTC/ETH/SOL 3 个同向 YES 信号 + 跨窗 15m XRP YES 信号
    mock_rows_step1 = [
        _mk_row("m-eth-5m", "ETHUSDT", end_5m, 8.0, 1.10, 300),
        _mk_row("m-btc-5m", "BTCUSDT", end_5m, 9.5, 1.30, 300),
        _mk_row("m-sol-5m", "SOLUSDT", end_5m, 7.5, 1.00, 300),
        _mk_row("m-xrp-15m", "XRPUSDT", end_15m, 7.0, 1.05, 900),
    ]
    for rec in mock_rows_step1:
        _entry_depth(rec, t_now, monkeypatch)
    current_scan = {"rows": mock_rows_step1, "clob_l2_count": 4, "auto_settled": [], "clob_health": {"ok": True, "status": "CLOB_ONLINE"}}

    import quant_system.prediction.auto_runner as ar_mod
    monkeypatch.setattr(ar_mod, "scan_prediction_opportunities", lambda **kwargs: current_scan)

    runner = PredictionAutoRunner(
        runtime_config_path=cfg_path,
        scan_path=scan_path,
        ledger_path=ledger_path,
        status_path=status_path,
    )
    res1 = runner.run_once(now=t_now)
    entries = res1["entries"]
    # 5m 同窗 3 币中只能开最强龙头 BTCUSDT，外加跨窗 15m XRPUSDT（半仓 0.55x 去重衰减）
    syms_opened = [e["symbol"] for e in entries]
    assert syms_opened == ["BTCUSDT", "XRPUSDT"]
    assert res1["skipped_beta_cluster"] == 2
    assert abs(entries[0]["stake_usd"] - 31.2) < 0.05  # 40 * 0.78 (entry_p=0.72 高价赔率衰减)
    assert abs(entries[1]["stake_usd"] - 17.16) < 0.05  # 31.2 * 0.55 (跨窗同向去重衰减)

    # 验证账本完整持久化了分离的 raw_model_prob_side 与无偏 mid_market_prob_side
    saved_ledger = PredictionPaperLedger(ledger_path=ledger_path).state
    btc_pos = next(p for p in saved_ledger["positions"] if p["market_id"] == "m-btc-5m")
    assert btc_pos["raw_model_prob_side"] == 0.89
    assert btc_pos["mid_market_prob_side"] == 0.70
    assert btc_pos["calibrated_prob_side"] == 0.85

    # 第 2 轮：中段温和洗盘（模型胜率仍 >= 0.52 > 买一价 0.50，期望值为正）绝不被盘中误杀
    mild_dip = dict(mock_rows_step1[1])
    mild_dip["z_price"] = -0.10
    mild_dip["calibrated_prob_yes"] = 0.54
    mild_dip["clob_best_bid_yes"] = 0.50
    mild_dip["clob_bid_depth_yes_usd"] = 250.0
    mild_dip["seconds_to_expiry"] = 95
    _exit_depth(mild_dip, t_now + timedelta(seconds=55))
    current_scan["rows"] = [mild_dip]
    res2_mild = runner.run_once(now=t_now + timedelta(seconds=55))
    assert len(res2_mild["early_exits"]) == 0

    # 第 3 轮：实质反向穿透开盘线（z=-0.50, 模型胜率跌至 0.36 < 买一价 0.40 - 2.5%），触发 AUTO_MID_EV_CUT 盘中期望值止损收回残值
    mid_rev = dict(mild_dip)
    mid_rev["z_price"] = -0.50
    mid_rev["calibrated_prob_yes"] = 0.36
    mid_rev["clob_best_bid_yes"] = 0.40
    mid_rev["seconds_to_expiry"] = 75
    _exit_depth(mid_rev, t_now + timedelta(seconds=75))
    current_scan["rows"] = [mid_rev]
    res3 = runner.run_once(now=t_now + timedelta(seconds=75))
    exits = res3["early_exits"]
    assert len(exits) == 1
    assert "AUTO_MID_EV_CUT" in exits[0]["reason"]


def test_combinatorial_arb_strict_full_clob_gate_rejects_gamma_ghosts() -> None:
    """全站组合套利扫描开启 require_clob_all_legs=True 时，缺失全腿 CLOB 深度的项绝不可标为 executable。"""
    ev_ghost = {
        "id": "ev-ghost",
        "title": "Ghost Liquidity NegRisk",
        "closed": False,
        "negRisk": True,
        "markets": [
            {"id": "g1", "groupItemTitle": "A", "question": "A?", "outcomePrices": '["0.20","0.80"]', "bestAsk": 0.20, "liquidityNum": 0.0, "clobTokenIds": '["tg1y","tg1n"]'},
            {"id": "g2", "groupItemTitle": "B", "question": "B?", "outcomePrices": '["0.25","0.75"]', "bestAsk": 0.25, "liquidityNum": 0.0, "clobTokenIds": '["tg2y","tg2n"]'},
            {"id": "g3", "groupItemTitle": "C", "question": "C?", "outcomePrices": '["0.30","0.70"]', "bestAsk": 0.30, "liquidityNum": 0.0, "clobTokenIds": '["tg3y","tg3n"]'},
        ],
    }
    res = scan_combinatorial_arbitrage(
        raw_events=[ev_ghost],
        clob_books_override={},
        fetch_clob_depth=True,
        require_clob_all_legs=True,
        persist=False,
    )
    assert res["executable_count"] == 0
    for op in res["opportunities"]:
        assert op["executable"] is False
        assert op["all_legs_clob_verified"] is False


def test_autopilot_orchestrator_schedules_caches_and_exposes_api(tmp_path: Path) -> None:
    """AutopilotOrchestrator 必须支持作业注册、同步执行、异常退避、缓存提取及 /api/autopilot/status 路由。"""
    orch = AutopilotOrchestrator(auto_register_defaults=False)
    calls = {"n": 0}

    def _ok_job() -> dict[str, Any]:
        calls["n"] += 1
        return {"ok": True, "summary": "mock done", "payload": {"val": 42}}

    def _bad_job() -> dict[str, Any]:
        raise RuntimeError("transient timeout")

    orch.register_job(job_id="j_ok", label_cn="测试成功", label_en="Test OK", interval_sec=30, initial_delay_sec=10, fn=_ok_job)
    orch.register_job(job_id="j_bad", label_cn="测试失败", label_en="Test Err", interval_sec=30, initial_delay_sec=10, fn=_bad_job)

    r1 = orch.run_job_now("j_ok")
    assert r1["ok"] is True
    assert orch.get_cached_payload("j_ok") == {"val": 42}

    r2 = orch.run_job_now("j_bad")
    assert r2["ok"] is False
    st = orch.get_status()
    assert st["job_count"] == 2
    j_ok_st = next(j for j in st["jobs"] if j["id"] == "j_ok")
    assert j_ok_st["ok_count"] == 1

    # 验证看板 HTTP GET /api/autopilot/status 可正常返回 200 JSON
    cfg_path = tmp_path / "cfg.json"
    save_runtime_config(UserRuntimeConfig(venue="binance"), cfg_path)
    srv = create_server(
        host="127.0.0.1",
        port=0,
        runtime_config_path=cfg_path,
        secrets_path=tmp_path / "sec.dpapi",
        kill_switch_path=tmp_path / "KILL",
        logs_dir=tmp_path / "logs",
        enable_background_feeds=False,
    )
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        url = f"http://127.0.0.1:{srv.server_port}/api/autopilot/status"
        with urllib.request.urlopen(url, timeout=5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        assert data["ok"] is True
        assert data["job_count"] >= 6
    finally:
        srv.shutdown()
        srv.server_close()


def test_compute_cross_asset_breadth_detects_consensus() -> None:
    """compute_cross_asset_breadth 必须准确统计多币种同步上涨广度与 BTC 龙头 1m 涨跌。"""
    ctx = {
        "BTCUSDT": {"spot_price": 61100.0, "klines": [{"close": 61000.0}, {"close": 61040.0}]},
        "ETHUSDT": {"spot_price": 1705.0, "klines": [{"close": 1700.0}, {"close": 1702.0}]},
        "SOLUSDT": {"spot_price": 73.5, "klines": [{"close": 73.0}, {"close": 73.2}]},
        "XRPUSDT": {"spot_price": 0.95, "klines": [{"close": 0.96}, {"close": 0.955}]},
    }
    now = datetime(2024, 1, 1, 0, 5, tzinfo=timezone.utc)
    for item in ctx.values():
        for i, bar in enumerate(item["klines"]):
            start = int(now.timestamp() * 1000) - (2 - i) * 60000
            bar.update(open_ms=start, close_ms=start + 59999,
                       open=bar["close"], high=bar["close"], low=bar["close"])
    br = compute_cross_asset_breadth(ctx, now=now)
    assert br["symbols_count"] == 4
    assert br["up_1m_count"] == 3
    assert br["down_1m_count"] == 1
    assert br["breadth_up_ratio"] == 0.75
    assert br["btc_ret_1m_pct"] > 0.05


def test_no_recursive_double_calibration_and_as_of_utc_blocks_early_exit_lookahead(tmp_path: Path) -> None:
    """验证（1）在线校准读 raw_model_prob_side 与 mid_market_prob_side 绝不二次压缩；（2）as_of_utc 严格封杀提前平仓未来穿越。"""
    t0 = datetime(2024, 12, 1, 10, 0, 0, tzinfo=timezone.utc)
    settled: list[dict[str, Any]] = []
    # 前 20 笔已到期记录：raw 极度高估 (0.90)，但 calibrated 已被压缩到 0.78，mid 0.75，实际 75% 胜
    for i in range(20):
        won = (i % 4) != 0
        y = 1.0 if won else 0.0
        t_avail = (t0 + timedelta(minutes=i)).isoformat(timespec="seconds")
        settled.append({
            **official_evidence(i, t0 + timedelta(minutes=i), pillar="LEGACY_5M", won=won, price=.77),
            "raw_model_prob_side": 0.90,
            "calibrated_prob_side": 0.78,
            "mid_market_prob_side": 0.75,
            "expiry_outcome_won": won,
            "outcome_won": won,
            "model_brier": round((0.78 - y) ** 2, 4),
            "market_brier": round((0.75 - y) ** 2, 4),
            "settled_utc": t_avail,
            "brier_available_utc": t_avail,
        })
    # 再追加 10 笔在 10:21 提前平仓但真实到期在 10:35 的 EARLY_EXIT 回填记录（回放时刻 10:25 绝不可偷看它们！）
    for _j in range(10):
        settled.append({
            "settlement_type": "EARLY_EXIT",
            "raw_model_prob_side": 0.92,
            "calibrated_prob_side": 0.84,
            "mid_market_prob_side": 0.75,
            "entry_prob": 0.77,
            "expiry_outcome_won": True,
            "outcome_won": True,
            "model_brier": 0.0256,
            "market_brier": 0.0625,
            "settled_utc": (t0 + timedelta(minutes=21)).isoformat(timespec="seconds"),
            "end_date": (t0 + timedelta(minutes=35)).isoformat(timespec="seconds"),
            "brier_backfilled_utc": (t0 + timedelta(minutes=36)).isoformat(timespec="seconds"),
            "brier_available_utc": (t0 + timedelta(minutes=36)).isoformat(timespec="seconds"),
        })

    # 在 10:25 回放时刻：必须严格排除 10 笔 10:36 才揭晓的未来回填单，仅保留 20 笔真已到期样本
    fit_1025 = fit_online_temperature_and_pooling({"settled": settled}, as_of_utc=t0 + timedelta(minutes=25))
    assert fit_1025["fitted"] is True
    assert fit_1025["sample_count"] == 20
    # 拟合基于 raw=0.90 vs mid=0.75（实际胜率 75%），应显著收缩 kappa（不会因误读已压缩的 0.78 而放宽）
    assert fit_1025["kappa"] <= 0.55

    # 校验账本 settle_market 与 backfill_early_exit_brier 公平使用 mid_market_prob_side 且设置 brier_available_utc
    lg = PredictionPaperLedger(ledger_path=tmp_path / "l.json", initial_capital=1000.0)
    lg.place_paper_bet(
        market_id="m-fair",
        question="BTC 5m",
        side="YES",
        entry_prob=0.74,  # 含 4c 滑点
        calibrated_prob_side=0.80,
        stake_usd=20.0,
        extra_meta={
            "is_crypto_short": True,
            "raw_model_prob_side": 0.86,
            "mid_market_prob_side": 0.70,
            "end_date": (t0 + timedelta(minutes=5)).isoformat(timespec="seconds"),
        },
        now=t0,
    )
    lg.close_position_early(market_id="m-fair", exit_prob=0.88, now=t0 + timedelta(minutes=2))
    bf = lg.backfill_early_exit_brier(market_id="m-fair", outcome_yes_won=True, now=t0 + timedelta(minutes=6))
    assert bf["ok"] is True
    # 市场基准 Brier 必须基于无偏 mid=0.70 -> (0.70 - 1.0)^2 = 0.09，而非含滑点的 entry=0.74 (0.0676)
    assert bf["market_brier"] == 0.09
    assert bf["entry_cost_brier"] == 0.0676
    rec = lg.state["settled"][-1]
    assert rec["brier_available_utc"] >= (t0 + timedelta(minutes=5, seconds=12)).isoformat(timespec="seconds")


def test_calendar_monotonicity_blocks_european_close_above_and_allows_barrier_touch(tmp_path: Path) -> None:
    """欧式单点收盘合约绝不可构成跨期限套利；仅美式单触及（reach/hit）允许，且套利篮子到期后自动释放现金。"""
    # 1) 欧式时点收盘：3月31日收盘 > $100k 不蕴含 6月30日收盘 > $100k -> 必须拦截！
    ev_euro = [
        {
            "id": "e1",
            "title": "BTC March",
            "closed": False,
            "markets": [{
                "id": "m_euro_mar",
                "question": "Will Bitcoin close above $100,000 on March 31?",
                "endDate": "2026-03-31T23:59:00Z",
                "outcomePrices": '["0.70","0.30"]',
                "bestAsk": 0.70,
                "clobTokenIds": '["ty_em","tn_em"]',
            }],
        },
        {
            "id": "e2",
            "title": "BTC June",
            "closed": False,
            "markets": [{
                "id": "m_euro_jun",
                "question": "Will Bitcoin close above $100,000 on June 30?",
                "endDate": "2026-06-30T23:59:00Z",
                "outcomePrices": '["0.50","0.50"]',
                "bestAsk": 0.50,
                "clobTokenIds": '["ty_ej","tn_ej"]',
            }],
        },
    ]
    books_euro = {
        "tn_em": {"best_bid": 0.28, "best_ask": 0.30, "asks": [{"price": 0.30, "size": 500}], "bids": [{"price": 0.28, "size": 500}], "book_source": "CLOB_L2"},
        "ty_ej": {"best_bid": 0.48, "best_ask": 0.50, "asks": [{"price": 0.50, "size": 500}], "bids": [{"price": 0.48, "size": 500}], "book_source": "CLOB_L2"},
    }
    res_euro = scan_combinatorial_arbitrage(
        raw_events=ev_euro,
        clob_books_override=books_euro,
        fetch_clob_depth=True,
        require_clob_all_legs=True,
        persist=False,
    )
    assert res_euro["monotonicity_count"] == 0

    # 2) 美式单触及（reach before date）：观察起始窗口严格嵌套（start_b <= start_a），3月底前触及严格蕴含 6月底前触及 -> 放行！
    ev_touch = [
        {
            "id": "t1",
            "title": "BTC Reach March",
            "closed": False,
            "startDate": "2026-01-01T00:00:00Z",
            "markets": [{
                "id": "m_t_mar",
                "question": "Will Bitcoin reach $100,000 before March 31?",
                "startDate": "2026-01-01T00:00:00Z",
                "eventStartTime": "2026-01-01T00:00:00Z",
                "endDate": "2026-03-31T23:59:00Z",
                "outcomePrices": '["0.70","0.30"]',
                "bestAsk": 0.70,
                "clobTokenIds": '["ty_tm","tn_tm"]',
            }],
        },
        {
            "id": "t2",
            "title": "BTC Reach June",
            "closed": False,
            "startDate": "2026-01-01T00:00:00Z",
            "markets": [{
                "id": "m_t_jun",
                "question": "Will Bitcoin reach $100,000 before June 30?",
                "startDate": "2026-01-01T00:00:00Z",
                "eventStartTime": "2026-01-01T00:00:00Z",
                "endDate": "2026-06-30T23:59:00Z",
                "outcomePrices": '["0.50","0.50"]',
                "bestAsk": 0.50,
                "clobTokenIds": '["ty_tj","tn_tj"]',
            }],
        },
    ]
    books_touch = {
        "tn_tm": {"best_bid": 0.28, "best_ask": 0.30, "asks": [{"price": 0.30, "size": 500}], "bids": [{"price": 0.28, "size": 500}], "book_source": "CLOB_L2"},
        "ty_tj": {"best_bid": 0.48, "best_ask": 0.50, "asks": [{"price": 0.50, "size": 500}], "bids": [{"price": 0.48, "size": 500}], "book_source": "CLOB_L2"},
    }
    res_touch = scan_combinatorial_arbitrage(
        raw_events=ev_touch,
        clob_books_override=books_touch,
        fetch_clob_depth=True,
        require_clob_all_legs=True,
        persist=False,
    )
    assert res_touch["monotonicity_count"] == 1
    assert res_touch["executable_count"] == 0

    # 3) 验证套利篮子到期后无官方结果绝不盲结记盈（仅标 PENDING_OFFICIAL_RESOLUTION），传入官方核验兑付后才释放现金
    lg = PredictionPaperLedger(ledger_path=tmp_path / "arb_lg.json", initial_capital=1000.0)
    op = res_touch["opportunities"][0]
    assert op["observe_only"] and op["hypothetical_roi_pct"] > 0 and op["guaranteed_roi_pct"] is None
    t_open = datetime(2026, 3, 1, 0, 0, tzinfo=timezone.utc)
    denied = lg.place_paper_arb_basket(
        arb_id=op["arb_id"],
        arb_type=op["arb_type"],
        title=op["title"],
        legs=op["legs"],
        bundle_units=50.0,
        guaranteed_payout_per_unit=1.0,
        now=t_open,
    )
    assert not denied["ok"] and lg.state["cash_usd"] == 1000
    from tests.quant_system.arb_evidence import synthetic_legs, synthetic_verdicts

    legs = synthetic_legs(dict.fromkeys("abc", .30), "2026-06-30T23:59:00Z")
    placed = lg.place_paper_arb_basket(
        arb_id="same-expiry", arb_type="COMPLETE_SET_YES", title="合成完备集",
        legs=legs,
        bundle_units=50, guaranteed_payout_per_unit=1, now=t_open,
    )
    assert placed["ok"] is True
    cash_after_open = lg.state["cash_usd"]
    assert cash_after_open < 1000.0
    t_settle = datetime(2026, 7, 1, 0, 5, tzinfo=timezone.utc)
    blind_settled = lg.settle_expired_arb_baskets(now=t_settle)
    assert blind_settled == []
    assert lg.state["arb_baskets"][0]["status"] == "PENDING_OFFICIAL_RESOLUTION"
    assert lg.state["cash_usd"] == cash_after_open

    settled_list = lg.settle_expired_arb_baskets(
        now=t_settle,
        official_payouts={"same-expiry": synthetic_verdicts(legs, t_settle)},
    )
    assert len(settled_list) == 1
    assert lg.state["arb_baskets"] == []
    assert lg.state["cash_usd"] > 1000.0


def test_closed_klines_filter_and_autopilot_never_mutates_alpha_x_or_ignores_kill_switch(
    tmp_path: Path, monkeypatch
) -> None:
    """验证未闭合 1m K 线被过滤、看板调度器绝不偷跑 Alpha-X 写账本，且 KILL_SWITCH 生效时阻断套利自动建仓。"""
    from quant_system.prediction.crypto_short_pricer import _closed_klines_only, estimate_parkinson_ewma_vol

    t_now_ms = 1_700_000_120_000.0
    klines = [
        {"open_ms": t_now_ms - 180_000, "close_ms": t_now_ms - 120_001, "open": 100.0, "high": 100.5, "low": 99.8, "close": 100.2},
        {"open_ms": t_now_ms - 120_000, "close_ms": t_now_ms - 60_001, "open": 100.2, "high": 100.8, "low": 100.0, "close": 100.6},
        # 未闭合的当前分钟残缺 K 线（close_ms > now_ms）
        {"open_ms": t_now_ms - 2_000, "close_ms": t_now_ms + 57_999, "open": 100.6, "high": 100.61, "low": 100.59, "close": 100.6},
    ]
    closed = _closed_klines_only(klines, now_ms=t_now_ms)
    assert len(closed) == 2
    vol = estimate_parkinson_ewma_vol(closed * 5)
    assert vol["sigma_1m"] > 0.0003

    # 验证 _job_crypto_omni_autopilot 只调用只读扫描，绝不调用 run_alpha_x_cycle
    cfg_path = tmp_path / "cfg.json"
    kill_path = tmp_path / "KILL_SWITCH"
    save_runtime_config(UserRuntimeConfig(venue="binance", prediction_auto_enabled=True), cfg_path)
    kill_path.write_text("EMERGENCY", encoding="utf-8")

    import quant_system.crypto_derivs.omni_scanner as omni_mod
    import quant_system.prism_core.alpha_x.crypto_runner as ax_mod

    monkeypatch.setattr(omni_mod, "scan_crypto_omni_matrix", lambda **kwargs: {"ok": True, "rows": [{"symbol": "BTCUSDT"}]})

    def _forbid_alpha_x(**kwargs):
        raise AssertionError("Dashboard AutopilotOrchestrator must NEVER invoke run_alpha_x_cycle!")

    monkeypatch.setattr(ax_mod, "run_alpha_x_cycle", _forbid_alpha_x)

    orch = AutopilotOrchestrator(
        runtime_config_path=cfg_path,
        kill_switch_path=kill_path,
        pred_ledger_path=tmp_path / "pred_lg.json",
        pred_arb_path=tmp_path / "pred_arb.json",
        auto_register_defaults=False,
    )
    res_omni = orch._job_crypto_omni_autopilot()
    assert res_omni["ok"] is True
    assert res_omni["payload"]["read_only"] is True

    # 验证 KILL_SWITCH 激活时 _job_pred_arb_radar 阻断自动成套建仓
    import quant_system.prediction.combinatorial_arb as arb_mod

    monkeypatch.setattr(
        arb_mod,
        "scan_combinatorial_arbitrage",
        lambda **kwargs: {
            "ok": True,
            "events_scanned": 1,
            "clob_books_loaded": 2,
            "opportunities": [{
                "arb_id": "cs_kill_test",
                "arb_type": "COMPLETE_SET_YES",
                "title": "Test",
                "executable": True,
                "all_legs_clob_verified": True,
                "cost_per_unit": 0.80,
                "capacity_usd": 200.0,
                "guaranteed_payout_per_unit": 1.0,
                "legs": [
                    {"market_id": "a", "side": "YES", "ask_price": 0.40},
                    {"market_id": "b", "side": "YES", "ask_price": 0.40},
                ],
            }],
        },
    )
    res_arb = orch._job_pred_arb_radar()
    assert res_arb["ok"] is True
    lg_after = PredictionPaperLedger(ledger_path=tmp_path / "pred_lg.json")
    assert lg_after.state.get("arb_baskets") in (None, [])


def test_l2_tick_recorder_and_ledger_archive_reset(tmp_path: Path) -> None:
    """验证 CLOB L2 点时快照按日 gzip 录制、无损回读，以及旧账本安全归档备份 + 纯净队列重置。"""
    from quant_system.prediction.l2_tick_recorder import (
        load_prediction_l2_snapshots,
        record_prediction_l2_snapshot,
        summarize_l2_recorder_status,
    )

    snap_dir = tmp_path / "l2_snapshots"
    t0 = datetime(2026, 12, 2, 0, 10, 0, tzinfo=timezone.utc)
    rows = [
        {
            "market_id": "m-btc-5m-1",
            "is_crypto_short": True,
            "book_source": "CLOB_L2",
            "underlying_symbol": "BTCUSDT",
            "short_interval_sec": 300,
            "seconds_to_expiry": 140,
            "spot_price": 61250.5,
            "window_open_price": 61180.0,
            "raw_model_prob_yes": 0.82,
            "calibrated_prob_yes": 0.78,
            "market_prob_yes": 0.74,
            "clob_best_bid_yes": 0.73,
            "clob_best_ask_yes": 0.75,
        },
        {
            "market_id": "m-gamma-ignored",
            "is_crypto_short": True,
            "book_source": "GAMMA_FALLBACK",
            "underlying_symbol": "ETHUSDT",
        },
    ]
    rec1 = record_prediction_l2_snapshot(rows, now=t0, snapshots_dir=snap_dir)
    rec2 = record_prediction_l2_snapshot(rows, now=t0 + timedelta(seconds=6), snapshots_dir=snap_dir)
    assert rec1["ok"] is True and rec1["recorded"] == 1
    assert rec2["ok"] is True and rec2["recorded"] == 1
    st = summarize_l2_recorder_status(snap_dir)
    assert st["files_count"] == 1
    assert st["total_bytes"] > 0
    frames = load_prediction_l2_snapshots(snap_dir)
    assert len(frames) == 2
    assert frames[0]["markets"][0]["market_id"] == "m-btc-5m-1"
    assert frames[0]["markets"][0]["clob_best_ask_yes"] == 0.75

    # 验证旧账本归档备份 + 纯净重置（不丢历史记录，清空旧持仓与死锁套利篮子）
    lg_path = tmp_path / "pred_ledger.json"
    lg = PredictionPaperLedger(ledger_path=lg_path, initial_capital=1000.0)
    lg.place_paper_bet(
        market_id="old-bet-1",
        question="Old v2 bet",
        side="YES",
        entry_prob=0.70,
        calibrated_prob_side=0.85,
        stake_usd=25.0,
        now=t0,
    )
    lg.settle_market(market_id="old-bet-1", outcome_yes_won=True, now=t0 + timedelta(minutes=5))
    arch = lg.archive_and_reset(initial_capital=1000.0, tag="v2_backup", now=t0 + timedelta(minutes=10))
    assert arch["ok"] is True
    assert arch["archived_settled_count"] == 1
    backup_file = Path(arch["archive_path"])
    assert backup_file.is_file()
    backup_doc = json.loads(backup_file.read_text(encoding="utf-8"))
    assert len(backup_doc["settled"]) == 1
    assert backup_doc["settled"][0]["market_id"] == "old-bet-1"

    reloaded = PredictionPaperLedger(ledger_path=lg_path)
    assert reloaded.state["cash_usd"] == 1000.0
    assert reloaded.state["settled"] == []
    assert reloaded.state["positions"] == []
    assert reloaded.state.get("arb_baskets") in (None, [])


def test_hard_tail_stop_and_odds_sizing_prevent_blowup_and_false_cooldown(
    tmp_path: Path, monkeypatch
) -> None:
    """高价低赔率单自动缩仓 + 闪崩无条件防归零硬止损，杜绝 -100% 归零及单笔误触熔断。"""
    t_now = datetime(2026, 12, 1, 21, 46, 50, tzinfo=timezone.utc)
    end_5m = "2026-12-01T21:50:00Z"
    cfg_path = tmp_path / "rt.json"
    scan_path = tmp_path / "scan.json"
    ledger_path = tmp_path / "ledger.json"
    status_path = tmp_path / "status.json"
    cfg = UserRuntimeConfig(
        prediction_auto_enabled=True,
        prediction_paper_capital_usd=1000.0,
        prediction_max_stake_usd=50.0,
        prediction_auto_min_edge_pct=3.0,
        prediction_auto_max_open=4,
        prediction_early_tp_prob=0.95,
        prediction_require_clob_l2=True,
        prediction_strategy_profile="sniper_85",
        prediction_alpha_mode="legacy_5m_twap",
        prediction_allow_mid_sl=True,
    )
    save_runtime_config(cfg, cfg_path)

    high_odds_row = {
        "market_id": "m-sol-5m-tail",
        "venue": "polymarket", "condition_id": "cond-sol", "clob_token_yes": "yes-sol",
        "underlying_symbol": "SOLUSDT",
        "question_zh": "【5分钟涨跌】Solana 收盘高于开盘？",
        "is_crypto_short": True,
        "window_started": True,
        "seconds_to_expiry": 190,
        "short_interval_sec": 300,
        "end_date": end_5m,
        "action": "BET_YES",
        "book_source": "CLOB_L2",
        "clob_depth_ok": True,
        "entry_slippage_bps": 18.0,
        "entry_price_prob": 0.76,
        "market_prob_yes": 0.76,
        "market_prob_no": 0.24,
        "raw_model_prob_yes": 0.88,
        "calibrated_prob_yes": 0.85,
        "calibrated_prob_no": 0.15,
        "net_edge_pct": 8.0,
        "suggested_stake_usd": 50.0,
        "z_price": 0.85,
        "clob_best_bid_yes": 0.75,
        "clob_bid_depth_yes_usd": 300.0,
        "jury_verdict": {"passed": True, "min_edge_required_pct": 1.5},
    }
    current_scan = {
        "rows": [high_odds_row],
        "clob_l2_count": 1,
        "auto_settled": [],
        "clob_health": {"ok": True, "status": "CLOB_ONLINE"},
    }
    import quant_system.prediction.auto_runner as ar_mod

    monkeypatch.setattr(ar_mod, "scan_prediction_opportunities", lambda **kwargs: current_scan)
    runner = PredictionAutoRunner(
        runtime_config_path=cfg_path,
        scan_path=scan_path,
        ledger_path=ledger_path,
        status_path=status_path,
    )

    # 1) 76¢ 昂贵负期望单必须被 sniper_85 (<=74¢) 走廊直接过滤，不再追高送人头
    _entry_depth(high_odds_row, t_now, monkeypatch)
    res_skip = runner.run_once(now=t_now)
    assert len(res_skip["entries"]) == 0, "sniper_85 必须拒买 >=75¢ 低赔率追高单"

    # 2) 73¢ 高价单放行并自动按 0.78x 赔率缩仓（50 * 0.78 = $39.0，低于满仓上限）
    high_odds_row["entry_price_prob"] = 0.73
    high_odds_row["market_prob_yes"] = 0.73
    high_odds_row["market_prob_no"] = 0.27
    high_odds_row["clob_best_bid_yes"] = 0.72
    _entry_depth(high_odds_row, t_now, monkeypatch)
    res1 = runner.run_once(now=t_now)
    assert len(res1["entries"]) == 1
    assert abs(res1["entries"][0]["stake_usd"] - 39.0) < 0.05

    # 3) 刚进场 35 秒正常盘中回踩至 46¢（剩 155s，50/50 震荡中枢）-> 绝不误杀自宫！
    shake_row = dict(high_odds_row)
    shake_row["z_price"] = -0.10
    shake_row["calibrated_prob_yes"] = 0.48
    shake_row["clob_best_bid_yes"] = 0.46
    shake_row["seconds_to_expiry"] = 155
    _exit_depth(shake_row, t_now + timedelta(seconds=35))
    current_scan["rows"] = [shake_row]
    res_shake = runner.run_once(now=t_now + timedelta(seconds=35))
    assert len(res_shake["early_exits"]) == 0, "46¢ 正常震荡中枢绝不该被过早洗盘砍仓"

    # 4) 尾段闪崩至 34¢（回撤 -53.4%）、哪怕模型滞后还在 0.56、盘口深度掉到 $5、仅剩 8 秒，
    #    必须触发 AUTO_HARD_TAIL_SL 硬止损收回残值，绝不死扛到 0¢ 归零！
    crash_row = dict(high_odds_row)
    crash_row["z_price"] = -0.15
    crash_row["calibrated_prob_yes"] = 0.56
    crash_row["clob_best_bid_yes"] = 0.34
    crash_row["clob_bid_depth_yes_usd"] = 5.0
    crash_row["seconds_to_expiry"] = 8
    _exit_depth(crash_row, t_now + timedelta(seconds=182))
    current_scan["rows"] = [crash_row]
    res2 = runner.run_once(now=t_now + timedelta(seconds=182))
    assert len(res2["early_exits"]) == 1
    ex = res2["early_exits"][0]
    assert "AUTO_HARD_TAIL_SL" in ex["reason"]
    assert ex["pnl_usd"] > -25.0  # 仅亏约 -$20.84，远小于归零 -$39/-$50！

    # 5) 单笔或极小微亏连败绝不误触 Hawkes 冷静锁死（streak_guard.in_cooldown == False）
    assert res2["daily_loss_halted"] is False
    assert res2["streak_guard"]["in_cooldown"] is False
    tiny_3 = {
        "settled": [
            {"pnl_usd": -2.0, "settled_utc": (t_now - timedelta(seconds=40)).isoformat(timespec="seconds")},
            {"pnl_usd": -3.0, "settled_utc": (t_now - timedelta(seconds=20)).isoformat(timespec="seconds")},
            {"pnl_usd": -1.5, "settled_utc": t_now.isoformat(timespec="seconds")},
        ]
    }
    g_tiny = compute_loss_streak_guard(tiny_3, now=t_now + timedelta(seconds=10), init_cap=1000.0)
    assert g_tiny["in_cooldown"] is False, "累计仅亏 $6.5 (<1.5%本金) 不应锁死 5m 引擎"
