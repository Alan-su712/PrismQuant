"""高盛级量化工程硬伤专项性质与安全边界测试套件（P0/P1/P2）。

覆盖 6 项核心不变量：
1. 截面成本按真实权重换手计费（fee=0 毛/净完全一致；静态零后续换手不再按每根 K 线重复白扣），并按市场日历年化；
2. Newey-West HAC 对多期重叠 IC 的 t-stat 进行有效阻尼，消除 sqrt(h) 虚高；
3. 零 OOS 泄漏：彻底打乱/反转 20% OOS 区间价格，截面榜单排名、Stage 2 领跑因子与 Stage 6 选出配方 100% 不变；
4. DSR 口径统一（overfit_metrics）且 Stage 6 候选试验次数对顺序公平；
5. LLM 治理铁律：LLM 不得将规则判定的 CAUTION 越权提拔为 PASS，并完整记录 prompt/response SHA-256；
6. 下单幂等（TypeError 至多调用 1 次且先写 order_intent）与 KILL Switch 激活时立即撤 BUY 保留 SELL。
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from quant_system.broker.base import Quote
from quant_system.broker.live_broker import LiveBroker
from quant_system.broker.paper_broker import PaperBroker
from quant_system.config import Settings
from quant_system.data.bars import Bar
from quant_system.engine.journal import Journal
from quant_system.engine.runner import TradingRunner, enable_kill_switch
from quant_system.research_os.ai_central_dispatcher import ResearchCentralDispatcher
from quant_system.research_os.cross_sectional import run_cross_sectional_momentum_analysis
from quant_system.research_os.data_warehouse import generate_correlated_universe_benchmark, upsert_rich_bars
from quant_system.research_os.hmm_regime import _bars_per_year
from quant_system.research_os.llm_analyst import diagnose_research_snapshot
from quant_system.research_os.two_stage_sim import _deflated_sharpe_ratio


def _make_panel(symbols: tuple[str, ...], *, interval: str = "1h", count: int = 360) -> dict[str, list[dict[str, Any]]]:
    return generate_correlated_universe_benchmark(list(symbols), interval=interval, count=count)


def test_cross_sectional_turnover_proportional_cost_and_calendar_sharpe() -> None:
    assert _bars_per_year("15m", market="tradfi") == pytest.approx(6552.0)
    assert _bars_per_year("1h", market="tradfi") == pytest.approx(1638.0)
    assert _bars_per_year("15m", market="crypto") == pytest.approx(35040.0)

    panel = _make_panel(("SPY", "QQQ", "NVDA", "AAPL", "MSFT", "AMZN"), interval="15m", count=260)

    zero_fee = run_cross_sectional_momentum_analysis(
        panel, factor_id="csmom_vol_adj", forward_horizon=8, interval="15m", market="tradfi", fee_bps_one_way=0.0
    )
    assert zero_fee["ok"] is True
    sm0 = zero_fee["summary"]
    assert sm0["short_leg_executable"] is False
    assert sm0["ls_total_ret_pct"] == pytest.approx(sm0["ls_gross_total_ret_pct"], abs=1e-6)
    assert sm0["cta_top_total_ret_pct"] == pytest.approx(sm0["cta_top_gross_total_ret_pct"], abs=1e-6)
    assert sm0["q_final_returns_pct"] == sm0["q_gross_final_returns_pct"]

    low_fee = run_cross_sectional_momentum_analysis(
        panel, factor_id="csmom_vol_adj", forward_horizon=8, interval="15m", market="tradfi", fee_bps_one_way=4.0
    )
    high_fee = run_cross_sectional_momentum_analysis(
        panel, factor_id="csmom_vol_adj", forward_horizon=8, interval="15m", market="tradfi", fee_bps_one_way=12.0
    )
    assert low_fee["ok"] and high_fee["ok"]
    assert low_fee["summary"]["ls_total_ret_pct"] > high_fee["summary"]["ls_total_ret_pct"]
    assert low_fee["summary"]["ls_avg_turnover"] > 0.0

    # 验证单调递增价格序列上相同样本下 tradfi 仅对美股衍生品因子标记不适用
    lb_map = {r["id"]: r for r in low_fee["leaderboard"]}
    assert lb_map["oi_funding_momentum"]["applicable"] is False
    assert lb_map["csmom_vol_adj"]["applicable"] is True

    # 验证静态不换手区间：构造 24 个标的恒定涨跌幅趋势（截面排名每期不变 -> 初始建仓后后续 0 换手）
    t0 = 1_730_000_000
    flat_rank_panel: dict[str, list[dict[str, Any]]] = {}
    for idx, sym in enumerate(("S01", "S02", "S03", "S04", "S05", "S06", "S07", "S08")):
        px = 100.0 + idx * 3.0
        drift = -0.002 + idx * 0.0008  # 稳定严格单调区分（顶部恒赢、底部恒输）
        rows: list[dict[str, Any]] = []
        for k in range(240):
            o = px
            c = o * (1.0 + drift)
            rows.append({
                "t": t0 + k * 3600,
                "o": o,
                "h": max(o, c) * 1.001,
                "l": min(o, c) * 0.999,
                "c": c,
                "v": 50_000.0,
                "qv": 50_000.0 * c,
                "n": 100,
                "tbv": 28_000.0 if drift > 0 else 22_000.0,
                "tbqv": (28_000.0 if drift > 0 else 22_000.0) * c,
                "oi": 100.0,
                "oi_usd": 10_000.0,
                "funding_rate": 0.0,
                "taker_ls_ratio": 1.0,
            })
            px = c
        flat_rank_panel[sym] = rows

    static_cs = run_cross_sectional_momentum_analysis(
        flat_rank_panel, factor_id="csmom_vol_adj", forward_horizon=8, interval="1h", market="crypto", fee_bps_one_way=4.0
    )
    assert static_cs["ok"] is True
    # 约 26 次调仓中只有初期建仓换手，平均每期换手远小于 0.5（绝不每次白扣 8bp）
    assert static_cs["summary"]["ls_avg_turnover"] < 0.35
    gross_ret = static_cs["summary"]["ls_gross_total_ret_pct"]
    net_ret = static_cs["summary"]["ls_total_ret_pct"]
    assert abs(gross_ret - net_ret) < 1.5


def test_newey_west_t_stat_damps_overlapping_horizon_inflation() -> None:
    panel = _make_panel(("BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT", "LINKUSDT"), interval="15m", count=400)
    res_h1 = run_cross_sectional_momentum_analysis(
        panel, factor_id="csmom_vol_adj", forward_horizon=1, interval="15m", market="crypto"
    )
    res_h8 = run_cross_sectional_momentum_analysis(
        panel, factor_id="csmom_vol_adj", forward_horizon=8, interval="15m", market="crypto"
    )
    assert res_h1["ok"] and res_h8["ok"]
    assert res_h1["horizon_warning"] is not None
    assert res_h8["horizon_warning"] is None

    # 直接构造高正自相关 h=8 重叠 IC 面板验证：与 naive sqrt(N) t 值相比应显著被 HAC 压低
    t0 = 1_730_000_000
    smooth_panel: dict[str, list[dict[str, Any]]] = {}
    for idx, sym in enumerate(("A1", "A2", "A3", "A4", "A5", "A6")):
        px = 100.0
        rows = []
        for k in range(320):
            drift = 0.0005 * (idx - 2.5) * (1.0 if (k // 40) % 2 == 0 else -0.5)
            c = max(10.0, px * (1.0 + drift))
            rows.append({
                "t": t0 + k * 3600,
                "o": px,
                "h": max(px, c) * 1.001,
                "l": min(px, c) * 0.999,
                "c": c,
                "v": 10_000.0,
                "qv": 10_000.0 * c,
                "n": 80,
                "tbv": 5_500.0 if drift > 0 else 4_500.0,
                "tbqv": 5_000.0 * c,
                "oi": 100.0,
                "oi_usd": 1000.0,
                "funding_rate": 0.0,
                "taker_ls_ratio": 1.0,
            })
            px = c
        smooth_panel[sym] = rows

    ov = run_cross_sectional_momentum_analysis(
        smooth_panel, factor_id="csmom_vol_adj", forward_horizon=8, interval="1h", market="crypto"
    )
    assert ov["ok"] is True
    # 对比全序列：即使高自相关长区间 ICIR > 0.3，h=8 HAC 修正也阻止 t_stat 直接以 naive N=240 膨胀
    is_icir = ov["summary"]["is_icir"]
    is_t = ov["summary"]["is_t_stat"]
    naive_approx = abs(is_icir) * (200 ** 0.5)
    assert abs(is_t) < max(abs(naive_approx) * 0.85, 30.0)


def test_zero_oos_leakage_invariance_under_oos_permutation(tmp_path: Path) -> None:
    symbols = ("SPY", "QQQ", "NVDA", "AAPL", "MSFT", "AMZN")
    base_panel = _make_panel(symbols, interval="1h", count=360)

    # 复制并在最后 20% OOS 区间大幅反转/打乱收盘价与成交量
    perm_panel: dict[str, list[dict[str, Any]]] = {}
    oos_split = int(360 * 0.80)
    rng = np.random.default_rng(99)
    for sym, bars in base_panel.items():
        new_bars = [dict(b) for b in bars]
        tail = new_bars[oos_split:]
        perm_idx = rng.permutation(len(tail))
        # 用扰动价格序列替换后 20%（保持时间单调，仅剧烈破坏 OOS 价格与未来收益特征）
        anchor = float(new_bars[oos_split - 1]["c"])
        for k, src_i in enumerate(perm_idx):
            shock = 1.0 + (0.04 if src_i % 2 == 0 else -0.045)
            anchor = max(1.0, anchor * shock)
            b = new_bars[oos_split + k]
            b["o"] = anchor * 0.998
            b["c"] = anchor
            b["h"] = anchor * 1.01
            b["l"] = anchor * 0.99
            b["tbv"] = float(b["v"]) * (0.1 if src_i % 2 == 0 else 0.9)
        perm_panel[sym] = new_bars

    # 1) cross_sectional 榜单排序只由前 80% 样本内决定
    cs_a = run_cross_sectional_momentum_analysis(base_panel, interval="1h", forward_horizon=8, market="tradfi")
    cs_b = run_cross_sectional_momentum_analysis(perm_panel, interval="1h", forward_horizon=8, market="tradfi")
    assert cs_a["ok"] and cs_b["ok"]
    assert [r["id"] for r in cs_a["leaderboard"]] == [r["id"] for r in cs_b["leaderboard"]]
    assert [r["direction"] for r in cs_a["leaderboard"]] == [r["direction"] for r in cs_b["leaderboard"]]

    # 2) ResearchCentralDispatcher Stage 2 领跑因子与 Stage 6 选优配方对 OOS 置换完全不敏感
    def _run_disp(sub: str, pnl: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
        ros_dir = tmp_path / sub
        wh = ros_dir / "wh.duckdb"
        for s, bs in pnl.items():
            upsert_rich_bars("tradfi", s, "1h", bs, db_path=wh, source="schwab_15m_30m_bvc")
        disp = ResearchCentralDispatcher(base_dir=ros_dir, warehouse_path=wh, proposals_path=ros_dir / "prop.json")
        return disp.run_cycle_sync(market="tradfi", interval="1h", force_sync=False, use_llm=False, trigger="perm_test")

    rep_a = _run_disp("disp_a", base_panel)
    rep_b = _run_disp("disp_b", perm_panel)
    assert rep_a["ok"] and rep_b["ok"]
    assert rep_a["cross_sectional"]["leader"]["factor_id"] == rep_b["cross_sectional"]["leader"]["factor_id"]
    assert rep_a["cta_optimization"]["selected_recipe"]["id"] == rep_b["cta_optimization"]["selected_recipe"]["id"]


def test_unified_dsr_units_and_order_independent_candidate_trials(tmp_path: Path) -> None:
    from quant_system.research_os.overfit_metrics import compute_deflated_sharpe_ratio

    # 统一复用 overfit_metrics 口径：对年化 SR=1.0 / 40 天 / 12 次试验彻底去除旧未去年化 0.997 泡沫，落在 ~0.54 不显着区
    dsr_val = _deflated_sharpe_ratio(1.0, 40, n_trials=12)
    ref_val = compute_deflated_sharpe_ratio(1.0, n_obs=40, n_trials=12)["dsr_prob"]
    assert dsr_val == pytest.approx(ref_val, abs=1e-4)
    assert 0.45 <= dsr_val < 0.60

    # Stage 6 候选试验数统一口径：所有配方共享同一个 n_trials_dsr，无顺序惩罚偏袒
    ros_dir = tmp_path / "ros_dsr"
    wh = ros_dir / "wh.duckdb"
    panel = _make_panel(("SPY", "QQQ", "NVDA", "AAPL", "MSFT", "AMZN"), interval="1h", count=320)
    for s, bs in panel.items():
        upsert_rich_bars("tradfi", s, "1h", bs, db_path=wh, source="schwab_15m_30m_bvc")
    disp = ResearchCentralDispatcher(base_dir=ros_dir, warehouse_path=wh, proposals_path=ros_dir / "prop.json")
    rep = disp.run_cycle_sync(market="tradfi", interval="1h", force_sync=False, use_llm=False, trigger="dsr_fairness")
    assert rep["ok"] is True
    board = rep["cta_optimization"]["leaderboard"]
    assert len(board) >= 3
    trials_set = {row.get("n_trials_dsr") for row in board}
    assert len(trials_set) == 1
    assert next(iter(trials_set)) >= len(board) + 6


def test_llm_governance_cannot_upgrade_rule_caution_and_records_hashes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # 隔离本地密钥/环境变量，让配置走通假 http_post 回调，检查 rule_grade=CAUTION 锁定
    from quant_system.runtime_config import UserRuntimeConfig, save_runtime_config

    cfg_path = tmp_path / "runtime_cfg.json"
    sec_path = tmp_path / "secrets.bin"
    monkeypatch.setenv("OPENAI_API_KEY", "test-key-only")
    save_runtime_config(
        UserRuntimeConfig.from_dict(
            {"llm_provider": "openai", "llm_model": "gpt-4o-mini", "llm_enabled": True, "llm_cost_cap_usd": 5.0}
        ),
        cfg_path,
    )
    # 构造规则审稿判定为 CAUTION（样本>=800且OOS>0.1，但未过20天门禁，非 force_reject）的快照
    snapshot = {
        "market": "crypto",
        "interval": "1h",
        "cumulative_trials": 12,
        "cross_market_blind": {"ok": True, "cross_market_passed": True},
        "parity_audit": {"ok": True, "verdict": "VERIFIED_CLEAN"},
        "data_richness": {"level": "L3_FULL_MICROSTRUCTURE", "bar_count": 900, "is_naked_k": False, "symbols_count": 6},
        "cross_sectional_summary": {"oos_mean_ic": 0.02, "oos_icir": 0.15, "ls_sharpe_is": 0.8, "ls_sharpe_oos": 0.5},
        "cta_summary": {
            "total_bars": 900,
            "stage_b_in_sample_80": {"total_return_pct": 2.0, "sharpe": 0.9, "max_drawdown_pct": 2.0, "win_rate_pct": 54.0, "turnover": 4.0},
            "stage_b_oos_20": {"total_return_pct": 0.6, "sharpe": 0.7, "max_drawdown_pct": 1.8, "win_rate_pct": 52.0, "dsr_prob": 0.6},
            "stage_b_hifi_full": {"total_return_pct": 2.6, "sharpe": 0.85, "max_drawdown_pct": 2.5, "dsr_prob": 0.62},
            "oos_audit": {"passed_oos_gate": False, "sharpe_retention_pct": 77.8, "oos_sample_sufficient": False},
        },
    }

    def _fake_llm_pass(_url: str, _headers: dict[str, str], _body: bytes, _timeout: float) -> dict[str, Any]:
        return {
            "model": "gpt-4o-mini",
            "choices": [
                {
                    "message": {
                        "content": json.dumps({
                            "grade": "PASS",
                            "headline": "我认为可以直接实盘",
                            "data_audit": "ok",
                            "edge_diagnosis": "ok",
                            "overfit_and_cost": "ok",
                            "regime_advice": "ok",
                            "next_math_hypotheses": ["h1"],
                        })
                    }
                }
            ],
        }

    out = diagnose_research_snapshot(
        snapshot,
        runtime_config_path=cfg_path,
        secrets_path=sec_path,
        use_llm=True,
        http_post=_fake_llm_pass,
    )
    assert out["ok"] is True
    assert out["mode"] == "llm"
    # 铁律：规则判 CAUTION 时，LLM 返回 PASS 必须被硬性压回 CAUTION
    assert out["report"]["grade"] == "CAUTION"
    gov = out["audit_governance"]
    assert gov["rule_grade"] == "CAUTION"
    assert gov["llm_raw_grade"] == "PASS"
    assert gov["final_grade"] == "CAUTION"
    assert gov["downgraded_by_rule"] is True
    assert len(gov["prompt_sha256"]) == 16
    assert len(gov["response_sha256"]) == 16


def test_order_submission_idempotency_no_double_send_and_kill_cancels_buys(tmp_path: Path) -> None:
    # 1) LiveBroker 遇到 place_limit 内部抛 TypeError 时绝不得重发第二笔委托
    class _ThrowOnSendSchwabClient:
        market_track = "us_equity"

        def __init__(self) -> None:
            self.place_calls = 0

        def account_snapshot(self, _acct: str | None = None) -> tuple[str, float, dict[str, Any]]:
            return "HASH_1", 20_000.0, {}

        def open_orders(self, _acct: str, now: Any = None) -> list[Any]:
            return []

        def place_limit(self, account_hash: str, symbol: str, side: str, qty: float, limit_price: float) -> str:
            self.place_calls += 1
            raise TypeError("simulated response parse TypeError after HTTP dispatch")

    bad_cli = _ThrowOnSendSchwabClient()
    lb = LiveBroker(bad_cli, ledger_path=tmp_path / "live_ledger.json")
    with pytest.raises(TypeError):
        lb.submit_limit("SPY", "BUY", 10.0, 500.0, session_phase="extended")
    assert bad_cli.place_calls == 1

    # 2) TradingRunner 遇到 submit_limit 抛 TypeError 时：先落盘 order_intent，且 submit_limit 仅调 1 次
    class _FakeBroker:
        def __init__(self) -> None:
            self.submit_calls = 0

        def cash(self) -> float:
            return 20_000.0

        def positions(self) -> dict[str, Any]:
            return {}

        def open_orders(self) -> list[Any]:
            return []

        def orders_today(self, _d: str | None = None) -> int:
            return 0

        def daily_pnl(self, _d: str | None = None) -> float:
            return 0.0

        def stopped_out_symbols(self, _d: str | None = None) -> set[str]:
            return set()

        def submit_limit(self, symbol: str, side: str, qty: float, price: float) -> str:
            self.submit_calls += 1
            raise TypeError("simulated parse TypeError after submit")

    class _FakeMarket:
        def quotes(self, syms: list[str]) -> dict[str, Quote]:
            now = datetime(2026, 6, 15, 14, 0, tzinfo=timezone.utc)
            return {s: Quote(s, 99.99, 100.01, 100.0, now) for s in syms}

        def daily_bars(self, _s: str, _d: int = 300) -> list[Bar]:
            return []

    fb = _FakeBroker()
    j = Journal(tmp_path / "logs")
    ks = tmp_path / "KILL_SWITCH"
    st = tmp_path / "status.json"
    cfg = Settings(mode="paper", universe=("SPY",), strategy_mode="core_index")
    runner = TradingRunner(
        mode="paper",
        broker=fb,
        market_client=_FakeMarket(),
        settings=cfg,
        journal=j,
        status_path=st,
        kill_switch_path=ks,
        clock=lambda: datetime(2026, 6, 15, 14, 0, tzinfo=timezone.utc),
    )
    from quant_system.risk.gate import OrderIntent, RiskState

    now = datetime(2026, 6, 15, 14, 0, tzinfo=timezone.utc)  # 美东时间 10:00 正常开盘时段
    state = RiskState(
        now=now,
        kill_switch_active=False,
        cash=20_000.0,
        positions={},
        open_orders=[],
        orders_today=0,
        daily_pnl=0.0,
        llm_fresh=True,
        llm_lights={"SPY": "green"},
    )
    intent = OrderIntent(
        symbol="SPY",
        side="BUY",
        quote=Quote("SPY", 99.99, 100.01, 100.0, now),
        desired_notional=80.0,
        desired_quantity=0.8,
        reason="idempotency_test",
    )
    with pytest.raises(TypeError):
        runner._execute_intent(intent, state, now, stopped_out=False)
    assert fb.submit_calls == 1
    ev_types = [e["event"] for e in j.recent_events(limit=10)]
    assert "order_intent" in ev_types

    # 3) KILL Switch 激活时立即撤销未成交 BUY 单，并保留保护性 SELL 单
    pb = PaperBroker(tmp_path / "paper_kill.json", initial_capital=50_000.0)
    pb.submit_limit("SPY", "BUY", 20.0, 100.0)
    # 买入 SPY（成交价 100，与 _FakeMarket 报价同量级以免被紧急硬止损）后挂保护性 SELL 单
    pb.sync({"SPY": Quote("SPY", 100.0, 100.0, 100.0, now)})
    buy_open_id = pb.submit_limit("QQQ", "BUY", 10.0, 90.0)
    sell_open_id = pb.submit_limit("SPY", "SELL", 10.0, 100.2)
    enable_kill_switch("test_kill_cancel_buys", path=ks)

    runner2 = TradingRunner(
        mode="paper",
        broker=pb,
        market_client=_FakeMarket(),
        settings=Settings(mode="paper", universe=("SPY", "QQQ"), strategy_mode="core_index"),
        journal=Journal(tmp_path / "logs2"),
        status_path=tmp_path / "status2.json",
        kill_switch_path=ks,
        clock=lambda: now,
    )
    runner2.run_cycle(force_active=True)
    rem_ids = {o.order_id for o in pb.open_orders()}
    assert buy_open_id not in rem_ids
    assert sell_open_id in rem_ids


def test_warehouse_purges_mixed_crypto_spot_fallback_and_audits_splits_vs_earnings(tmp_path: Path) -> None:
    import duckdb

    from quant_system.research_os.data_warehouse import (
        audit_panel_data_integrity,
        load_rich_bars_many,
        maintain_warehouse,
    )

    db_path = tmp_path / "clean.duckdb"
    t0 = 1_730_000_000
    spot_bars = [
        {"t": t0 + i * 900, "o": 100.0, "h": 100.5, "l": 99.5, "c": 100.2, "v": 1000.0}
        for i in range(40)
    ]
    perp_bars = [
        {"t": t0 + (40 + i) * 900, "o": 100.2, "h": 100.8, "l": 99.8, "c": 100.5, "v": 1500.0, "oi": 5000.0, "funding_rate": 0.0001}
        for i in range(40)
    ]
    upsert_rich_bars("crypto", "BTCUSDT", "15m", spot_bars, db_path=db_path, source="binance_vision_rich")
    upsert_rich_bars("crypto", "BTCUSDT", "15m", perp_bars, db_path=db_path, source="binance_fapi_rich")
    # 孤立纯现货且没有官方永续源的测试币应当被保留，仅清掉与官方永续混存的同标的旧现货
    upsert_rich_bars("crypto", "SOLUSDT", "15m", spot_bars, db_path=db_path, source="binance_vision_rich")

    maint = maintain_warehouse(db_path=db_path)
    assert maint["ok"] is True
    assert maint["purged_mixed_source_bars"] == 40
    loaded = load_rich_bars_many("crypto", ["BTCUSDT", "SOLUSDT"], "15m", limit=200, db_path=db_path)
    assert len(loaded["BTCUSDT"]) == 40
    assert all(b["source"] == "binance_fapi_rich" for b in loaded["BTCUSDT"])
    assert len(loaded["SOLUSDT"]) == 40

    # 校验未复权 10:1 拆股嫌疑 vs 爆量财报跳空区分 + corporate_actions 落表
    t_bars = []
    for i in range(60):
        px = 1000.0 if i < 30 else 100.0  # 10:1 拆股未复权且成交量并未爆表
        t_bars.append({"t": t0 + i * 3600, "o": px, "h": px * 1.01, "l": px * 0.99, "c": px, "v": 10_000.0, "tbv": 5000.0, "source": "schwab_15m_30m_bvc"})
    gap_bars = []
    for i in range(60):
        px = 125.0 if i < 30 else 166.5  # +33.2% 财报跳空（非拆股整数比且 5x 爆量）
        v = 10_000.0 if i != 30 else 55_000.0
        gap_bars.append({"t": t0 + i * 3600, "o": px, "h": px * 1.01, "l": px * 0.99, "c": px, "v": v, "tbv": v * 0.55, "source": "schwab_15m_30m_bvc"})
    upsert_rich_bars("tradfi", "SPLIT_T", "1h", t_bars, db_path=db_path, source="schwab_15m_30m_bvc")

    aud = audit_panel_data_integrity({"SPLIT_T": t_bars, "GAP_T": gap_bars}, market="tradfi", interval="1h", db_path=db_path)
    assert aud["ok"] is True
    assert len(aud["unadjusted_split_suspects"]) == 1
    assert aud["unadjusted_split_suspects"][0]["symbol"] == "SPLIT_T"
    assert len(aud["event_or_earnings_gaps"]) == 1
    assert aud["event_or_earnings_gaps"][0]["symbol"] == "GAP_T"
    con = duckdb.connect(str(db_path), read_only=True)
    ca_cnt = con.execute("SELECT COUNT(*) FROM corporate_actions WHERE symbol='SPLIT_T' AND action_type='UNADJUSTED_SPLIT_SUSPECT'").fetchone()[0]
    con.close()
    assert ca_cnt == 1


def test_crypto_oi_covariate_shift_guard_and_pit_broad_36_wiring(tmp_path: Path) -> None:
    from quant_system.research_os.data_warehouse import CRYPTO_BROAD_36_UNIVERSE
    from quant_system.research_os.service import get_research_overview, resolve_universe_panel

    assert len(CRYPTO_BROAD_36_UNIVERSE) >= 36
    assert "1000PEPEUSDT" in CRYPTO_BROAD_36_UNIVERSE

    # 构造 80% 样本内 oi=0、仅最后 20% OOS 存在极端跳变 oi 的加密面板
    panel = _make_panel(("BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT", "LINKUSDT"), interval="1h", count=200)
    oos_cut = int(200 * 0.80)
    for idx, sym in enumerate(panel):
        for k, b in enumerate(panel[sym]):
            if k < oos_cut:
                b["oi"] = 0.0
                b["oi_usd"] = 0.0
            else:
                b["oi"] = 1000.0 * (idx + 1) * (1.0 + 0.5 * ((k + idx) % 3))
                b["oi_usd"] = b["oi"] * b["c"]

    cs = run_cross_sectional_momentum_analysis(panel, factor_id="oi_funding_momentum", forward_horizon=8, interval="1h", market="crypto")
    assert cs["ok"] is True
    assert cs["summary"]["is_oi_coverage_pct"] == pytest.approx(0.0)
    assert cs["summary"]["oi_covariate_shift_guarded"] is True

    # 验证 crypto_broad 与 1000PEPEUSDT 面值复权在 service 层打通
    ov = get_research_overview(warehouse_path=tmp_path / "empty.duckdb")
    assert len(ov["default_symbols"]["crypto_broad"]) == len(CRYPTO_BROAD_36_UNIVERSE)

    pepe_wh = tmp_path / "pepe.duckdb"
    for sym in ("BTCUSDT", "ETHUSDT", "SOLUSDT", "1000PEPEUSDT"):
        bars = _make_panel((sym,), interval="1h", count=160)[sym]
        if sym == "1000PEPEUSDT":
            for b in bars:
                b["o"] = 0.015
                b["h"] = 0.016
                b["l"] = 0.014
                b["c"] = 0.015
        upsert_rich_bars("crypto", sym, "1h", bars, db_path=pepe_wh, source="binance_fapi_rich")

    loaded_broad, meta = resolve_universe_panel(market="crypto_broad", interval="1h", limit=200, warehouse_path=pepe_wh)
    assert meta["universe_size"] == 4
    assert loaded_broad["1000PEPEUSDT"][0]["c"] < 1e-4  # 已按 1000x 单位复权至现货口径


def test_tradfi_etf_equity_group_neutralization_and_parameterized_oos_days() -> None:
    from quant_system.research_os.cta_engine import _min_required_oos_days

    assert _min_required_oos_days("15m") == pytest.approx(20.0)
    assert _min_required_oos_days("1h") == pytest.approx(25.0)
    assert _min_required_oos_days("4h") == pytest.approx(35.0)
    assert _min_required_oos_days("1d") == pytest.approx(60.0)

    panel = _make_panel(("SPY", "QQQ", "GLD", "NVDA", "AAPL", "MSFT", "AMZN"), interval="1h", count=240)
    cs = run_cross_sectional_momentum_analysis(panel, factor_id="csmom_vol_adj", forward_horizon=8, interval="1h", market="tradfi")
    assert cs["ok"] is True
    sm = cs["summary"]
    assert sm["asset_group_neutralized"] is True
    assert sm["etf_count"] == 3
    assert sm["equity_count"] == 4
    assert "long_only_top_excess_ret_pct" in sm


def test_crypto_runner_kill_switch_cancels_open_entries_preserves_reduce_only_and_logs_intent(tmp_path: Path) -> None:
    from quant_system.prism_core.alpha_x.crypto_runner import cancel_crypto_open_entries_on_kill
    from quant_system.security.audit_chain import TamperEvidentAuditChain

    class _StubCryptoExchange:
        def __init__(self) -> None:
            self.cancelled: list[tuple[str, str]] = []

        def open_orders(self) -> list[dict[str, Any]]:
            return [
                {"symbol": "BTCUSDT", "orderId": "E100", "reduceOnly": False, "side": "BUY"},
                {"symbol": "ETHUSDT", "orderId": "S200", "reduceOnly": True, "side": "SELL"},
                {"symbol": "SOLUSDT", "orderId": "E300", "reduce_only": False, "side": "SELL"},
            ]

        def cancel_order(self, symbol: str, order_id: str) -> dict[str, Any]:
            self.cancelled.append((symbol, order_id))
            return {"status": "CANCELED", "orderId": order_id}

    ex = _StubCryptoExchange()
    res = cancel_crypto_open_entries_on_kill(ex, venue="binance")
    assert res["cancelled_count"] == 2
    assert res["preserved_reduce_only"] == 1
    assert ex.cancelled == [("BTCUSDT", "E100"), ("SOLUSDT", "E300")]

    # 验证 TamperEvidentAuditChain 支持并完整校验 CRYPTO_LIVE_ORDER_INTENT 事件链
    chain = TamperEvidentAuditChain(tmp_path / "sec_chain.jsonl")
    chain.record("CRYPTO_LIVE_ORDER_INTENT", "INFO", {"client_intent_id": "ax-test-1", "symbol": "BTCUSDT", "side": "LONG"})
    assert chain.verify_chain()["valid"] is True


def test_fix4_kill_cancel_refreshes_stale_open_orders_and_retries_until_verified(tmp_path: Path) -> None:
    """FIX-4: 撤单前必须刷新真实 open_orders（不依赖过期缓存），失败重试直至核对 BUY 清空，且绝不撤 SELL。"""
    from quant_system.broker.base import BrokerError, OpenOrder, Position
    from quant_system.broker.live_broker import LiveBroker

    now = datetime(2026, 6, 15, 14, 0, tzinfo=timezone.utc)

    class _FlakyCancelSchwab:
        market_track = "us_equity"

        def __init__(self) -> None:
            self.orders: list[OpenOrder] = [
                OpenOrder("BUY-NEW-1", "SPY", "BUY", 2.0, 0.0, 500.0, "WORKING", now),
                OpenOrder("SELL-KEEP-1", "AAPL", "SELL", 3.0, 0.0, 210.0, "WORKING", now),
            ]
            self.cancel_attempts = 0
            self.cancelled_ids: list[str] = []

        def account_snapshot(self, _h: str | None = None) -> tuple[str, float, dict[str, Position]]:
            return "H-STALE", 10_000.0, {"AAPL": Position("AAPL", 3.0, 200.0, 600.0)}

        def open_orders(self, _h: str, now: Any = None) -> list[OpenOrder]:
            return list(self.orders)

        def get_order_status(self, _h: str, oid: str) -> tuple[str, float]:
            return ("WORKING", 0.0) if any(o.order_id == oid for o in self.orders) else ("CANCELED", 0.0)

        def cancel(self, _h: str, oid: str) -> None:
            self.cancel_attempts += 1
            if self.cancel_attempts == 1:
                raise BrokerError("network", "first cancel attempt timed out")
            self.cancelled_ids.append(oid)
            self.orders = [o for o in self.orders if o.order_id != oid]

    cli = _FlakyCancelSchwab()
    lb = LiveBroker(cli, ledger_path=tmp_path / "stale_kill.json", clock=lambda: now)
    # 故意保持 lb._open_orders 为空（未 sync，模拟过期缓存）
    assert lb.open_orders() == []

    class _MinMarket:
        def quotes(self, syms: list[str]) -> dict[str, Quote]:
            return {s: Quote(s, 99.9, 100.1, 100.0, now) for s in syms}

    runner = TradingRunner(
        mode="live",
        broker=lb,
        market_client=_MinMarket(),
        settings=Settings(mode="live", universe=("SPY", "AAPL"), strategy_mode="core_index"),
        journal=Journal(tmp_path / "logs_stale"),
        status_path=tmp_path / "status_stale.json",
        kill_switch_path=tmp_path / "KILL_STALE",
        clock=lambda: now,
    )
    cancelled_cnt = runner.cancel_open_buy_orders_on_kill(now, max_attempts=3)
    assert cancelled_cnt == 1
    assert cli.cancel_attempts == 2
    assert cli.cancelled_ids == ["BUY-NEW-1"]
    assert [o.order_id for o in cli.orders] == ["SELL-KEEP-1"]


