"""PrismQuant 机构级 CTA 四大进化支柱 + 模拟盘验毒 + 红队审讯官专项回归测试。

验证五大核心能力：
1. 组合与风控层进化：跨品种相关性聚类降权（N_eff / 去拥挤）与极端波动/相关坍缩动态去杠；
2. 经济学正交 Carry 因子：Crypto 资金费率 Carry 与 TradFi 波动率期限结构 Carry 在震荡市独立供血；
3. 反数据窥探累计 DSR 账本 + 跨市场「一字不改」零调参空间盲测门禁；
4. 执行层确定性进化：UTC 资金费率结算/整点插针/美股竞价窗口拦截（不拦止损）+ Maker Post-Only + TWAP/VWAP 拆单；
5. 模拟盘回测逐笔对齐验毒（拦截隐性漂移/乐观滑点）+ AI 冷酷五维红队审讯一票否决（含先验记忆泄漏警示）与 HTTP 接口。
"""

from __future__ import annotations

import json
import math
import threading
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from quant_system.broker.base import Quote
from quant_system.dashboard.server import create_server
from quant_system.research_os.ai_central_dispatcher import ResearchCentralDispatcher
from quant_system.research_os.cta_engine import (
    run_cross_market_blind_validation,
    run_pure_math_cta_pipeline,
)
from quant_system.research_os.cta_execution import (
    compute_correlation_cluster_weights,
    compute_extreme_vol_deleverage_scale,
    evaluate_execution_timing_window,
    plan_cta_execution_slices,
)
from quant_system.research_os.data_warehouse import generate_correlated_universe_benchmark, upsert_rich_bars
from quant_system.research_os.llm_analyst import diagnose_research_snapshot
from quant_system.research_os.shadow_paper_bridge import ShadowPaperBridge


def _make_panel(
    symbols: tuple[str, ...],
    *,
    count: int = 240,
    interval_sec: int = 900,
    drifts: tuple[float, ...] | None = None,
    chop_osc: bool = False,
    funding_map: dict[str, float] | None = None,
    seed: int = 11,
) -> dict[str, list[dict[str, Any]]]:
    rng = np.random.default_rng(seed)
    t0 = 1796000000
    panel: dict[str, list[dict[str, Any]]] = {}
    for idx, sym in enumerate(symbols):
        px = 100.0 * (idx + 1)
        bars: list[dict[str, Any]] = []
        d = drifts[idx] if drifts and idx < len(drifts) else 0.0012 * (1 if idx % 2 == 0 else -1)
        fr_val = float((funding_map or {}).get(sym, 0.0))
        for i in range(count):
            if chop_osc:
                # 均值为零的交替锯齿横盘震荡：动量信号近乎归零，专用于检验正交 Carry 独立供血
                ret = 0.0025 * (1.0 if i % 2 == 0 else -1.0) + float(rng.normal(0.0, 0.0004))
                tbv_ratio = 0.50
            else:
                ret = d + 0.002 * math.sin(i / 6.0 + idx) + float(rng.normal(0.0, 0.0025))
                tbv_ratio = 0.56 if d > 0 else 0.44
            px = max(1.0, px * (1.0 + ret))
            vol = 1500.0 + idx * 120.0
            row: dict[str, Any] = {
                "t": t0 + i * interval_sec,
                "o": round(px * 0.999, 6),
                "h": round(px * 1.0035, 6),
                "l": round(px * 0.9965, 6),
                "c": round(px, 6),
                "v": vol,
                "qv": vol * px,
                "n": 180,
                "tbv": vol * tbv_ratio,
                "tbqv": vol * tbv_ratio * px,
            }
            if funding_map is not None:
                row["funding_rate"] = fr_val
                row["oi"] = 80_000.0 + i * 25.0
                row["oi_usd"] = row["oi"] * px
            bars.append(row)
        panel[sym] = bars
    return panel


def test_correlation_cluster_decrowding_penalizes_collinear_assets() -> None:
    rng = np.random.default_rng(42)
    T = 120
    common = rng.normal(0.001, 0.015, size=(T, 1))
    # 前 4 只资产高度共线（rho > 0.92），第 5 只完全独立正交
    collinear = common + rng.normal(0.0, 0.002, size=(T, 4))
    indep = rng.normal(0.0005, 0.015, size=(T, 1))
    ret_win = np.hstack([collinear, indep])
    raw_w = np.array([0.20, 0.20, 0.20, 0.20, 0.20], dtype=np.float64)

    res = compute_correlation_cluster_weights(ret_win, raw_w, corr_threshold=0.70, max_cluster_gross=0.55)
    adj = res["weights"]

    assert res["cluster_count"] == 2
    assert res["max_cluster_size"] == 4
    # 高相关簇被大幅去拥挤降权，独立资产保持原本完整权重
    assert res["crowding_haircut_pct"] > 25.0
    assert float(adj[4]) == pytest.approx(0.20, abs=1e-6)
    assert all(float(adj[i]) < float(adj[4]) * 0.78 for i in range(4))
    # 有效独立押注数 N_eff 诚实落在 1.5 ~ 2.5，而非天真的 5.0
    assert 1.3 <= res["effective_n_bets"] <= 2.7

    # 极端高波与全市场相关性坍缩联动去杠杆
    calm = compute_extreme_vol_deleverage_scale(0.20, 0.25, short_long_vol_ratio=1.0, mean_abs_corr=0.30)
    crisis = compute_extreme_vol_deleverage_scale(0.65, 0.25, short_long_vol_ratio=2.1, mean_abs_corr=0.86)
    assert calm["tail_scale"] == 1.0
    assert crisis["tail_triggered"] is True
    assert crisis["corr_crisis_triggered"] is True
    assert crisis["tail_scale"] < 0.65


def test_orthogonal_carry_generates_alpha_in_flat_chop_regime() -> None:
    syms = ("BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT")
    # 震荡无趋势行情 + 持续永续资金费率差
    chop_panel = _make_panel(
        syms,
        count=220,
        interval_sec=3600,
        chop_osc=True,
        funding_map={
            "BTCUSDT": 0.00065,   # +6.5 bps/8h 多头极拥挤 -> 空头收租
            "ETHUSDT": 0.00055,   # +5.5 bps/8h
            "SOLUSDT": -0.00050,  # -5.0 bps/8h 空头极拥挤 -> 多头收租
            "BNBUSDT": 0.0,
        },
        seed=99,
    )

    with_carry = run_pure_math_cta_pipeline(
        chop_panel,
        market="crypto",
        interval="1h",
        w_carry=0.25,
        enable_orthogonal_carry=True,
        enable_alphax_tactical=False,
        fast_mode=True,
    )
    no_carry = run_pure_math_cta_pipeline(
        chop_panel,
        market="crypto",
        interval="1h",
        w_carry=0.0,
        enable_orthogonal_carry=False,
        enable_alphax_tactical=False,
        fast_mode=True,
    )

    assert with_carry["ok"] is True
    attr = with_carry["orthogonal_carry_attribution"]
    assert attr["enabled"] is True
    assert attr["carry_source"] == "funding_rate_basis"
    assert attr["range_active_bars"] >= 1
    assert abs(attr["momentum_vs_carry_corr"]) < 0.65
    # 开启正交 Carry 后，震荡市不再彻底熄火，且比关闭 Carry 的震荡空跑明显获得费率套息补偿
    assert with_carry["stage_b_hifi_full"]["total_return_pct"] > no_carry["stage_b_hifi_full"]["total_return_pct"]


def test_cross_market_zero_retune_blind_validation_catches_overfit_and_passes_trend() -> None:
    tradfi_syms = ("SPY", "QQQ", "NVDA", "MSFT", "GLD")
    crypto_syms = ("BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT")

    src_trend = _make_panel(
        tradfi_syms,
        count=240,
        interval_sec=3600,
        drifts=(0.0028, 0.0025, 0.0032, 0.0018, 0.0002),
        seed=5,
    )
    tgt_universal_trend = _make_panel(
        crypto_syms,
        count=240,
        interval_sec=3600,
        drifts=(0.0030, 0.0024, -0.0026, -0.0022),
        funding_map={"BTCUSDT": 0.0001, "ETHUSDT": 0.0001, "SOLUSDT": -0.0001, "BNBUSDT": -0.0001},
        seed=6,
    )
    # 构造专克趋势策略的暴烈高频交替反抽噪音市场（让跨市场单市场过拟合配方当场暴露崩盘）
    tgt_whipsaw_crash: dict[str, list[dict[str, Any]]] = {}
    t0 = 1796000000
    for idx, sym in enumerate(crypto_syms):
        px = 100.0 * (idx + 1)
        bars: list[dict[str, Any]] = []
        for i in range(240):
            # 每 6 根完成拉高出货再反转暴捶：正好在调仓滞后点挨两边打脸
            phase = (i // 3) % 2
            ret = 0.018 if phase == (idx % 2) else -0.020
            px = max(1.0, px * (1.0 + ret))
            bars.append({
                "t": t0 + i * 3600,
                "o": px * 0.998,
                "h": px * 1.006,
                "l": px * 0.994,
                "c": px,
                "v": 2000.0,
                "qv": 2000.0 * px,
                "tbv": 1400.0 if ret > 0 else 600.0,
                "tbqv": (1400.0 if ret > 0 else 600.0) * px,
            })
        tgt_whipsaw_crash[sym] = bars

    frozen_rcp = {
        "w_csmom": 0.35,
        "w_tsmom": 0.40,
        "w_orderflow": 0.15,
        "w_oi_fr": 0.10,
        "w_carry": 0.10,
        "top_k": 2,
        "rebalance_bars": 6,
        "no_trade_band": 0.02,
        "mtf_trend_filter": False,
        "target_vol_ann": 0.32,
        "high_vol_scale": 0.50,
    }

    ok_res = run_cross_market_blind_validation(
        src_trend,
        tgt_universal_trend,
        source_market="tradfi",
        target_market="crypto",
        interval="1h",
        frozen_recipe=frozen_rcp,
    )
    assert ok_res["ok"] is True
    assert len(ok_res["frozen_params_sha256"]) == 16
    assert ok_res["cross_market_passed"] is True
    assert ok_res["verdict_code"] == "UNIVERSAL_CTA_PASSED"

    fail_res = run_cross_market_blind_validation(
        src_trend,
        tgt_whipsaw_crash,
        source_market="tradfi",
        target_market="crypto",
        interval="1h",
        frozen_recipe=frozen_rcp,
    )
    assert fail_res["ok"] is True
    # 同一份冻结指纹
    assert fail_res["frozen_params_sha256"] == ok_res["frozen_params_sha256"]
    assert fail_res["cross_market_passed"] is False
    assert fail_res["verdict_code"] == "SINGLE_MARKET_OVERFIT_REJECTED"


def test_execution_timing_window_guards_funding_and_top_of_hour_but_never_blocks_stops() -> None:
    # 1) Crypto 资金费率结算窗口（UTC 00:00, 08:00, 16:00 ± 5m）
    dt_fund = datetime(2026, 6, 15, 7, 57, tzinfo=timezone.utc)
    g_fund = evaluate_execution_timing_window(dt_fund, market="crypto", is_protective_exit=False)
    assert g_fund["allow_immediate"] is False
    assert g_fund["window_state"] == "CRYPTO_FUNDING_PIN_WINDOW"
    assert g_fund["maker_offset_mult"] >= 2.0

    # 2) Crypto 每小时整点插针薄盘口（10:59 UTC）
    dt_hr = datetime(2026, 6, 15, 10, 59, tzinfo=timezone.utc)
    g_hr = evaluate_execution_timing_window(dt_hr, market="crypto", is_protective_exit=False)
    assert g_hr["allow_immediate"] is False
    assert g_hr["window_state"] == "TOP_OF_HOUR_ILLIQUIDITY"

    # 3) Crypto 正常流动性时段（10:25 UTC）
    dt_norm = datetime(2026, 6, 15, 10, 25, tzinfo=timezone.utc)
    g_norm = evaluate_execution_timing_window(dt_norm, market="crypto", is_protective_exit=False)
    assert g_norm["allow_immediate"] is True
    assert g_norm["window_state"] == "NORMAL_LIQUIDITY"

    # 4) TradFi 美股开盘竞价剧震窗（夏令时 09:32 ET = 13:32 UTC）
    dt_us_open = datetime(2026, 6, 15, 13, 32, tzinfo=timezone.utc)
    g_us = evaluate_execution_timing_window(dt_us_open, market="tradfi", is_protective_exit=False)
    assert g_us["allow_immediate"] is False
    assert g_us["window_state"] == "TRADFI_AUCTION_VOL_WINDOW"

    # 5) 保护性止损/熔断单：任何时刻 100% 零延迟放行
    for bad_dt, mkt in ((dt_fund, "crypto"), (dt_hr, "crypto"), (dt_us_open, "tradfi")):
        bypass = evaluate_execution_timing_window(bad_dt, market=mkt, is_protective_exit=True)
        assert bypass["allow_immediate"] is True
        assert bypass["window_state"] == "PROTECTIVE_BYPASS"


def test_maker_post_only_and_twap_vwap_slicer_saves_friction() -> None:
    dt_ok = datetime(2026, 6, 15, 10, 25, tzinfo=timezone.utc)
    # 小额买单 & 卖单：生成严格 Post-Only 被动挂单（绝不吃盘口）
    p_buy = plan_cta_execution_slices(
        symbol="BTCUSDT",
        side="BUY",
        order_notional_usd=400.0,
        ref_price=50_000.0,
        bid=49_995.0,
        ask=50_005.0,
        bar_dollar_volume=100_000.0,
        market="crypto",
        ts=dt_ok,
    )
    assert p_buy["order_mode"] == "MAKER_POST_ONLY"
    assert p_buy["post_only"] is True
    assert p_buy["slice_count"] == 1
    assert p_buy["limit_price"] <= 49_995.0 < 50_005.0
    assert p_buy["saved_friction_bps"] > 2.0

    p_sell = plan_cta_execution_slices(
        symbol="BTCUSDT",
        side="SELL",
        order_notional_usd=400.0,
        ref_price=50_000.0,
        bid=49_995.0,
        ask=50_005.0,
        bar_dollar_volume=100_000.0,
        market="crypto",
        ts=dt_ok,
    )
    assert p_sell["limit_price"] >= 50_005.0 > 49_995.0

    # 大单按参与度阈值自动 TWAP / VWAP 拆片且切片总额精确相等
    p_twap = plan_cta_execution_slices(
        symbol="BTCUSDT",
        side="BUY",
        order_notional_usd=8_000.0,
        ref_price=50_000.0,
        bid=49_995.0,
        ask=50_005.0,
        bar_dollar_volume=100_000.0,  # 2% participation = $2000/slice -> 4 slices
        market="crypto",
        ts=dt_ok,
    )
    assert p_twap["order_mode"] == "TWAP_MAKER_SLICED"
    assert p_twap["slice_count"] == 4
    assert sum(s["notional_usd"] for s in p_twap["slices"]) == pytest.approx(8_000.0, abs=0.05)
    assert p_twap["saved_friction_bps"] > 3.0

    p_vwap = plan_cta_execution_slices(
        symbol="BTCUSDT",
        side="BUY",
        order_notional_usd=8_000.0,
        ref_price=50_000.0,
        bar_dollar_volume=100_000.0,
        recent_vol_profile=[100.0, 200.0, 300.0, 400.0, 500.0, 500.0],
        market="crypto",
        ts=dt_ok,
    )
    assert p_vwap["order_mode"] == "VWAP_MAKER_SLICED"
    assert p_vwap["slice_count"] == 4
    assert p_vwap["slices"][-1]["weight"] > p_vwap["slices"][0]["weight"]
    assert sum(s["notional_usd"] for s in p_vwap["slices"]) == pytest.approx(8_000.0, abs=0.05)


@pytest.mark.parametrize("receipt_fraction_ns", [0, 941_992_401])
def test_dispatcher_cumulative_trials_dsr_and_cross_market_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, receipt_fraction_ns: int,
) -> None:
    from quant_system.research_os import data_warehouse as wh

    base = tmp_path / "ros"
    db_path = base / "market_warehouse.duckdb"
    tradfi_panel = generate_correlated_universe_benchmark(["SPY", "QQQ", "NVDA", "AAPL", "MSFT", "AMZN"], interval="15m", count=320)
    # 固定两次检查的时钟，分别覆盖已可见和下一秒才可见的收据。
    t0 = 1796000000
    last = max(t0 + 320 * 900, tradfi_panel["SPY"][-1]["t"] + 900)
    now_ns = (last + 3600) * 10**9 + receipt_fraction_ns
    monkeypatch.setattr(wh, "_receipt_ns", lambda: now_ns)
    for sym, bars in tradfi_panel.items():
        upsert_rich_bars("tradfi", sym, "15m", bars, db_path=db_path, source="yahoo_5m_bvc")

    # 在 DuckDB 对侧写入剧烈反趋势撕扯崩盘加密仓，检验跨市场门禁是否会当场枪毙晋升
    for idx, sym in enumerate(["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT", "DOGEUSDT"]):
        px = 100.0 * (idx + 1)
        bad_bars: list[dict[str, Any]] = []
        for i in range(320):
            phase = (i // 3) % 2
            ret = 0.020 if phase == (idx % 2) else -0.023
            px = max(1.0, px * (1.0 + ret))
            bad_bars.append({
                "t": t0 + i * 900,
                "o": px * 0.998,
                "h": px * 1.006,
                "l": px * 0.994,
                "c": px,
                "v": 2000.0,
                "qv": 2000.0 * px,
                "n": 150,
                "tbv": 1500.0 if ret > 0 else 500.0,
                "tbqv": (1500.0 if ret > 0 else 500.0) * px,
            })
        upsert_rich_bars("crypto", sym, "15m", bad_bars, db_path=db_path, source="binance_rich")

    disp = ResearchCentralDispatcher(base_dir=base, warehouse_path=db_path)
    r1 = disp.run_cycle_sync(market="tradfi", interval="15m", force_sync=False, use_llm=False, trigger="evo_cross_check")
    assert r1["ok"] is True
    assert r1["evolution"]["cumulative_trials"] >= 4
    cm_info = r1["evolution"]["cross_market_blind"]
    assert cm_info["status"] == "evaluated"
    assert cm_info["cross_market_passed"] is False
    # 对侧跨市场盲测失败时，即使原本没有冠军，也不得晋升伪冠军！
    assert r1["evolution"]["promoted"] is False
    assert "跨市场空间盲测失败" in str(r1["evolution"]["verdict_cn"])

    now_ns += 10**9
    r2 = disp.run_cycle_sync(market="tradfi", interval="15m", force_sync=False, use_llm=False, trigger="evo_trials_inc")
    assert r2["evolution"]["promoted"] is False
    if receipt_fraction_ns:
        assert r2["idle"] and r2["requires_revalidation"]
        assert r2["evolution"]["scientific_gate_reasons"] == ["VALIDATION_INPUT_CHANGED"]
        assert r2["evolution"]["cumulative_trials"] == r1["evolution"]["cumulative_trials"]
        return
    assert r2["diagnostic_only"] is True
    assert r2["evolution"]["cumulative_trials"] > r1["evolution"]["cumulative_trials"]


def test_shadow_paper_backtest_parity_auditor_detects_clean_and_poisoned_drift(tmp_path: Path) -> None:
    base = tmp_path / "ros_parity"
    db_path = base / "wh.duckdb"
    panel = generate_correlated_universe_benchmark(["SPY", "QQQ", "NVDA", "AAPL", "MSFT", "AMZN"], interval="15m", count=260)
    for sym, bars in panel.items():
        upsert_rich_bars("tradfi", sym, "15m", bars, db_path=db_path, source="yahoo_5m_bvc")

    bridge = ShadowPaperBridge(base_dir=base, warehouse_path=db_path, initial_capital=10_000.0)
    bridge.deploy_recipe({
        "recipe_id": "parity_test_v1",
        "label_cn": "验毒对照 CTA",
        "market": "tradfi",
        "interval": "15m",
        "rebalance_bars": 6,
        "no_trade_band": 0.04,
        "mtf_trend_filter": True,
        "expected_slippage_bps": 3.0,
    })

    # 逐根推进五拍。报价和行情窗口来自同一时点，不使用未来收盘或重复计步。
    for stop in range(256, 261):
        prefix = {sym: bars[:stop] for sym, bars in panel.items()}
        quotes = {
            sym: Quote(symbol=sym, bid=bars[-1]["c"] * 0.9998, ask=bars[-1]["c"] * 1.0002,
                       last=bars[-1]["c"], timestamp=datetime.fromtimestamp(bars[-1]["t"], tz=timezone.utc))
            for sym, bars in prefix.items()
        }
        st = bridge.step_forward_paper(quotes_override=quotes, panel_override=prefix)
        assert st["ok"] is True
    assert bridge.step_forward_paper(quotes_override=quotes, panel_override=panel)["code"] == "DUPLICATE_BAR_TIMESTAMP"

    # 1) 同代码重放应完全干净对齐
    clean_audit = bridge.audit_paper_backtest_parity(panel_override=panel)
    assert clean_audit["ok"] is True
    assert clean_audit["verdict"] == "DIAGNOSTIC_ONLY"
    assert not clean_audit["timing_verified"]
    assert clean_audit["signal_agreement_pct"] >= 95.0
    assert clean_audit["weight_l1_drift"] < 0.05
    promo_ok = bridge.promote_to_live_candidate(note="clean parity check", force=False)
    assert not promo_ok["ok"] and not bridge.list_live_candidates()

    # 2) 人为注入信号漂移/重绘毒素（模拟模拟盘实际建仓与回测重跑结果背道而驰）
    bridge._state["parity_history"][-1]["target_weights"] = {"TSLA": 0.90}
    poison_audit = bridge.audit_paper_backtest_parity(panel_override=panel)
    assert poison_audit["ok"] is True
    assert poison_audit["verdict"] == "POISON_DETECTED_BLOCK"
    assert poison_audit["weight_l1_drift"] > 0.35

    # 验毒未通过必须阻止实盘候选包非强制导出
    blocked = bridge.promote_to_live_candidate(note="should block poisoned", force=False)
    assert blocked["ok"] is False
    assert "验毒未通过" in str(blocked["error"])


def test_red_team_llm_auditor_and_http_endpoints(tmp_path: Path) -> None:
    panel = _make_panel(("BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT"), count=220, interval_sec=3600, seed=17)
    cta = run_pure_math_cta_pipeline(panel, market="crypto", interval="1h", rebalance_bars=6, fast_mode=True)

    # 即使假装 LLM 返回了 PASS，只要跨市场盲测失败或模拟盘验毒拦阻，红队审讯必须一票否决降级为 REJECT
    def _fake_soft_llm(**kwargs: Any) -> dict[str, Any]:
        return {
            "status_code": 200,
            "data": {
                "choices": [
                    {
                        "message": {
                            "content": json.dumps({
                                "grade": "PASS",
                                "headline": "看起来很好",
                                "data_audit": "样本充分",
                                "edge_diagnosis": "有效",
                                "overfit_and_cost": "可控",
                                "regime_advice": "牛市强",
                                "next_math_hypotheses": ["h1", "h2", "h3"],
                            })
                        }
                    }
                ]
            },
        }

    diag_kill = diagnose_research_snapshot(
        {
            "market": "crypto",
            "interval": "1h",
            "cumulative_trials": 45,
            "cross_market_blind": {"ok": True, "cross_market_passed": False, "verdict_cn": "跨市场崩盘"},
            "parity_audit": {"ok": True, "verdict": "POISON_DETECTED_BLOCK", "summary_cn": "模拟盘严重漂移"},
            "cta_summary": cta,
        },
        use_llm=True,
        http_post=_fake_soft_llm,
    )
    assert diag_kill["ok"] is True
    assert diag_kill["report"]["grade"] == "REJECT"
    rt = diag_kill["report"]["red_team_interrogation"]
    assert len(rt) == 5
    by_id = {x["id"]: x for x in rt}
    assert by_id["llm_prior_memory_leakage"]["status"] == "WARN"
    assert by_id["cross_market_spatial_blind"]["status"] == "KILL"
    assert by_id["paper_parity_and_execution"]["status"] == "KILL"

    # 仅在隔离仓给这批合成分钟线设置截至当时的接收时间。
    from quant_system.research_os.data_warehouse import warehouse_connection
    db_path = tmp_path / "research_os" / "market_warehouse.duckdb"
    bars = [dict(b, t=1577836800 + i * 900, source="yahoo_5m_bvc")
            for i, b in enumerate(_make_panel(("SPY",), count=320, interval_sec=900)["SPY"])]
    upsert_rich_bars("tradfi", "SPY", "15m", bars, db_path=db_path, source="yahoo_5m_bvc")
    with warehouse_connection(db_path) as con:
        con.execute("UPDATE rich_bar_versions SET available_ts=ts+901, received_ns=(ts+901)*1000000000")

    # HTTP 端点联调验证
    srv = create_server(
        "127.0.0.1",
        0,
        status_path=tmp_path / "status.json",
        paper_ledger_path=tmp_path / "paper.json",
        live_ledger_path=tmp_path / "live.json",
        runtime_config_path=tmp_path / "cfg.json",
        secrets_path=tmp_path / "sec.bin",
    )
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        root = f"http://127.0.0.1:{srv.server_port}"
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

        def _post(p: str, body: dict) -> tuple[int, dict]:
            req = urllib.request.Request(
                f"{root}{p}",
                data=json.dumps(body).encode("utf-8"),
                method="POST",
                headers={"Content-Type": "application/json", "Origin": root, "X-PrismQuant-Token": srv.csrf_token},
            )
            with opener.open(req, timeout=20) as r:
                return r.status, json.loads(r.read().decode("utf-8"))

        st1, dep = _post("/api/research/shadow/deploy-factor", {
            "formula": "ts_zscore(ts_ema(orderflow_imbalance, 6), 20)",
            "market": "tradfi",
            "symbol": "SPY",
            "interval": "15m",
        })
        assert st1 == 200 and dep["ok"] is True

        st2, step_res = _post("/api/research/shadow/step", {})
        assert st2 == 200 and step_res["ok"] is True

        # 接收时点被改到决策之后，原影跑必须返回明确的未验证结果。
        with warehouse_connection(db_path) as con:
            con.execute("UPDATE rich_bar_versions SET available_ts=4102444800, received_ns=4102444800000000000")
        with pytest.raises(urllib.error.HTTPError) as failure:
            _post("/api/research/shadow/parity-audit", {})
        with failure.value as response:
            assert response.code == 400
            parity_res = json.loads(response.read())
        assert not parity_res["ok"] and parity_res["verdict"] == "UNVERIFIED"
        assert not parity_res["timing_verified"]
    finally:
        srv.shutdown()
        srv.server_close()


def test_fast_backtest_custom_date_range_and_three_tier_cache_speed(tmp_path: Path, monkeypatch) -> None:
    """验证快速回测自定义日期区间（DuckDB SQL 索引直切 + 边界校验）与三级缓存极速命中。"""
    from quant_system.research_os.data_warehouse import get_symbol_date_range
    from quant_system.research_os.service import run_two_stage_simulation_service

    db_path = tmp_path / "fast_bt.duckdb"
    # 构造 40 天 × 24 根/天 = 960 根 1h 富 K 线（2026-01-01 起）
    t0 = int(datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc).timestamp())
    bars: list[dict[str, Any]] = []
    px = 50_000.0
    for i in range(960):
        px = max(1000.0, px * (1.0 + 0.0004 + 0.003 * math.sin(i / 8.0)))
        bars.append({
            "t": t0 + i * 3600,
            "o": px * 0.999,
            "h": px * 1.003,
            "l": px * 0.997,
            "c": px,
            "v": 2500.0,
            "qv": 2500.0 * px,
            "n": 210,
            "tbv": 1350.0 if (i % 5 < 3) else 1150.0,
            "tbqv": (1350.0 if (i % 5 < 3) else 1150.0) * px,
        })
    # 截至 19 日最后一秒，最后一根小时线仍未闭合。次日收齐后再补其余行。
    from quant_system.research_os import data_warehouse as wh
    cutoff = t0 + 19 * 86400 - 1
    monkeypatch.setattr(wh, "_receipt_ns", lambda: cutoff * 10**9)
    upsert_rich_bars("crypto", "BTCUSDT", "1h", bars[:19*24-1], db_path=db_path, source="binance_rich")
    monkeypatch.setattr(wh, "_receipt_ns", lambda: (cutoff+1) * 10**9)
    upsert_rich_bars("crypto", "BTCUSDT", "1h", bars[19*24-1:19*24], db_path=db_path, source="binance_rich")
    monkeypatch.setattr(wh, "_receipt_ns", lambda: (t0+40*86400) * 10**9)
    upsert_rich_bars("crypto", "BTCUSDT", "1h", bars[19*24:], db_path=db_path, source="binance_rich")
    complete = wh.load_rich_bars_from_warehouse("crypto", "BTCUSDT", "1h", start_ts=t0+9*86400,
                                                end_ts=cutoff, as_of_ts=cutoff+1, db_path=db_path)
    assert len(complete) == 240

    # 1) 毫秒级仓内日期边界查询
    bounds = get_symbol_date_range("crypto", "BTCUSDT", "1h", db_path=db_path)
    assert bounds["available"] is True
    assert bounds["min_date"] == "2026-01-01"
    assert bounds["max_date"] == "2026-02-09"
    assert bounds["total_bars"] == 960

    # 2) 起止日期倒挂拦截
    bad_range = run_two_stage_simulation_service(
        formula="ts_zscore(ts_ema(orderflow_imbalance, 6), 20)",
        market="crypto",
        symbol="BTCUSDT",
        interval="1h",
        start_date="2026-02-05",
        end_date="2026-01-10",
        warehouse_path=db_path,
    )
    assert bad_range["ok"] is False
    assert "不能晚于" in str(bad_range["error"])

    # 3) 自定义 10 天区间回测（验证 SQL 直切 + 短窗口防挑拣警示 + 冷态首次构建缓存）
    cold = run_two_stage_simulation_service(
        formula="ts_zscore(ts_ema(orderflow_imbalance, 6), 20)",
        market="crypto",
        symbol="BTCUSDT",
        interval="1h",
        start_date="2026-01-10",
        end_date="2026-01-19",
        warehouse_path=db_path,
    )
    assert cold["ok"] is True
    assert cold["date_range"]["start_date"] == "2026-01-10"
    assert cold["date_range"]["end_date"] == "2026-01-19"
    assert cold["date_range"]["short_window_caution"] is True
    assert cold["sample_bars"] == 239
    assert cold["data_meta"]["available_range"]["min_date"] == "2026-01-01"
    assert cold["data_meta"]["applied_range"]["custom_filtered"] is True

    # 4) 同一日期段切换因子公式/调参 -> 必须 3 级缓存全命中，极速响应！
    hot = run_two_stage_simulation_service(
        formula="ts_zscore(close, 20)",
        market="crypto",
        symbol="BTCUSDT",
        interval="1h",
        start_date="2026-01-10",
        end_date="2026-01-19",
        entry_z=0.65,
        warehouse_path=db_path,
    )
    assert hot["ok"] is True
    assert hot["perf"]["candle_cache_hit"] is True
    assert hot["perf"]["feature_cache_hit"] is True
    assert hot["perf"]["hmm_cache_hit"] is True
    assert hot["perf"]["total_ms"] < 120.0
