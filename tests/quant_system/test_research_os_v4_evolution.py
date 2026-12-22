"""Research OS v4 全链路闭环测试：
1. CTA 换手死区缓冲区 (no_trade_band) 与多周期趋势滤波 (mtf_trend_filter) 降低换手验证；
2. 美股 50 股机构宽池常量与 DuckDB maintain_warehouse() 压缩清理自愈；
3. 美股另类微结构因子桥接层 (OPRA GEX + SEC 缓存信号)；
4. 独立隔离模拟盘前向影跑桥 (ShadowPaperBridge) 部署 → 推进撮合 → Reality Gap → 重置；
5. AI 中央科研调度台受控自进化 (冠军晋级 + 失败指纹记忆防重复踩坑)；
6. 新增 6 个 /api/research/shadow/* 与 /api/research/warehouse/maintain HTTP 端点端到端验证。
"""

from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import pytest

from quant_system.broker.base import Quote
from quant_system.dashboard.server import create_server
from quant_system.research_os.ai_central_dispatcher import ResearchCentralDispatcher
from quant_system.research_os.cta_engine import run_pure_math_cta_pipeline
from quant_system.research_os.data_warehouse import (
    TRADFI_BROAD_50_UNIVERSE,
    generate_correlated_universe_benchmark,
    maintain_warehouse,
    upsert_rich_bars,
)
from quant_system.research_os.footprint_engine import upsert_agg_trades_to_warehouse
from quant_system.research_os.shadow_paper_bridge import ShadowPaperBridge
from quant_system.research_os.tradfi_alt_factors import compute_tradfi_alt_overlay


def test_cta_no_trade_band_and_mtf_filter_reduce_turnover() -> None:
    panel = generate_correlated_universe_benchmark(["SPY", "QQQ", "NVDA", "AAPL", "MSFT", "AMZN"], interval="15m", count=420)
    base = run_pure_math_cta_pipeline(panel, market="tradfi", interval="15m", rebalance_bars=6, no_trade_band=0.0, mtf_trend_filter=False)
    buffered = run_pure_math_cta_pipeline(panel, market="tradfi", interval="15m", rebalance_bars=6, no_trade_band=0.08, mtf_trend_filter=True)
    assert base["ok"] is True and buffered["ok"] is True
    assert buffered["three_tier_bridge"]["no_trade_band"] == 0.08
    assert buffered["three_tier_bridge"]["mtf_trend_filter"] is True
    assert buffered["three_tier_bridge"]["band_skipped_trades"] > 0
    assert buffered["stage_b_hifi_full"]["turnover"] < base["stage_b_hifi_full"]["turnover"]


def test_tradfi_broad_50_universe_alt_factors_and_warehouse_maintenance(tmp_path: Path) -> None:
    assert len(TRADFI_BROAD_50_UNIVERSE) >= 50
    assert "SPY" in TRADFI_BROAD_50_UNIVERSE and "NVDA" in TRADFI_BROAD_50_UNIVERSE

    alt = compute_tradfi_alt_overlay(["SPY", "QQQ", "NVDA"], max_gex_symbols=3)
    assert alt["ok"] is True
    assert alt["symbol_count"] == 3
    for item in alt["items"]:
        assert -1.0 <= item["alt_score"] <= 1.0

    # 验证 maintain_warehouse 清理过期逐笔并保留新逐笔 + 执行 CHECKPOINT
    db_path = tmp_path / "maint.duckdb"
    panel = generate_correlated_universe_benchmark(["SPY"], interval="15m", count=200)
    upsert_rich_bars("tradfi", "SPY", "15m", panel["SPY"], db_path=db_path, source="yahoo_5m_bvc")

    now_ms = int(time.time() * 1000)
    old_ms = now_ms - 14 * 86400 * 1000
    upsert_agg_trades_to_warehouse(
        "SPY",
        [
            {"agg_id": 1, "ts_ms": old_ms, "price": 500.0, "qty": 10.0, "quote_qty": 5000.0, "is_buyer_maker": False},
            {"agg_id": 2, "ts_ms": now_ms - 60000, "price": 501.0, "qty": 10.0, "quote_qty": 5010.0, "is_buyer_maker": False},
        ],
        source="test",
        db_path=db_path,
    )
    maint = maintain_warehouse(db_path=db_path, max_agg_age_days=7)
    assert maint["ok"] is True
    assert maint["deleted_expired_ticks"] == 1
    assert maint["total_bars"] == 200


def test_shadow_paper_bridge_deploy_step_and_reality_gap(tmp_path: Path) -> None:
    base = tmp_path / "ros"
    db_path = base / "market_warehouse.duckdb"
    panel = generate_correlated_universe_benchmark(["SPY", "QQQ", "NVDA", "AAPL", "MSFT", "AMZN"], interval="15m", count=320)
    for sym, bars in panel.items():
        upsert_rich_bars("tradfi", sym, "15m", bars, db_path=db_path, source="yahoo_5m_bvc")

    bridge = ShadowPaperBridge(base_dir=base, warehouse_path=db_path, initial_capital=10000.0)
    dep = bridge.deploy_recipe({
        "recipe_id": "low_friction_mtf_v1",
        "elite_factor_formulas": [{"id": "rank5", "formula": "cs_rank(ret_5)", "weight": 1.0}],
        "elite_blend_weight": 0.18,
        "label_cn": "低换手死区×多周期滤波",
        "market": "tradfi",
        "interval": "15m",
        "rebalance_bars": 12,
        "no_trade_band": 0.04,
        "mtf_trend_filter": True,
        "expected_oos_sharpe": 1.8,
        "expected_slippage_bps": 3.0,
    })
    assert dep["ok"] is True and dep["active"] is True
    assert dep["equity_usd"] == 10000.0
    assert bridge.get_status()["recipe"]["elite_factor_formulas"][0]["id"] == "rank5"
    assert bridge.get_status()["recipe"]["elite_blend_weight"] == 0.18

    # 构造确定性带 4bps 盘口价差的报价并推进一拍影跑
    now = datetime.now(timezone.utc)
    quotes = {
        sym: Quote(symbol=sym, bid=bars[-1]["c"] * 0.9998, ask=bars[-1]["c"] * 1.0002, last=bars[-1]["c"], timestamp=now)
        for sym, bars in panel.items()
    }
    step1 = bridge.step_forward_paper(quotes_override=quotes, panel_override=panel)
    assert step1["ok"] is True
    assert step1["step_count"] == 1
    assert len(step1["equity_curve"]) == 1
    assert "reality_gap" in step1

    paused = bridge.toggle_active(False)
    assert paused["ok"] is True and paused["active"] is False

    reset = bridge.reset_ledger()
    assert reset["ok"] is True and reset["equity_usd"] == 10000.0 and reset["step_count"] == 0


@pytest.mark.parametrize("clear_trend", [False, True], ids=["stress_rejection", "promotion"])
def test_ai_dispatcher_self_evolution_and_shadow_http_endpoints(tmp_path: Path, clear_trend: bool) -> None:
    base = tmp_path / "research_os"
    db_path = base / "market_warehouse.duckdb"
    # 原始样例在淘汰负贡献因子后双滑点不合格，必须拒绝。正向样例仅增强合成训练段的截面趋势。
    import math as _math

    syms = ["SPY", "QQQ", "NVDA", "AAPL", "MSFT", "AMZN"]
    panel = generate_correlated_universe_benchmark(syms, interval="1d", count=960)
    drift_by_sym = {"NVDA": 0.0056, "MSFT": 0.0044, "QQQ": 0.0026, "SPY": 0.0001, "AMZN": -0.0016, "AAPL": -0.0028}
    for s_idx, (sym, bars) in enumerate(panel.items()):
        d_rate = drift_by_sym[sym]
        mult = 1.0
        enriched: list[dict] = []
        for idx, b in enumerate(bars):
            prev_mult = mult
            wiggle = 0.030 * _math.sin(idx * 0.43 + s_idx * 1.1) + 0.012 * (1.0 if (idx + s_idx) % 2 == 0 else -1.0)
            drift = 1.5 * d_rate if clear_trend and idx < 768 else d_rate
            mult *= max(0.80, 1.0 + drift + wiggle)
            o = round(float(b["o"]) * prev_mult, 4)
            c = round(float(b["c"]) * mult, 4)
            h = round(max(float(b["h"]) * mult, o, c) * 1.008, 4)
            lo = round(min(float(b["l"]) * mult, o, c) * 0.992, 4)
            v = float(b["v"])
            tb_ratio = 0.70 if d_rate >= 0.002 else (0.52 if d_rate > 0.0 else 0.34)
            enriched.append({
                **b,
                "o": o,
                "h": h,
                "l": lo,
                "c": c,
                "qv": round(v * c, 2),
                "tbv": round(v * tb_ratio, 3),
                "tbqv": round(v * c * tb_ratio, 2),
            })
        upsert_rich_bars("tradfi", sym, "1d", enriched, db_path=db_path, source="yahoo_1d_bvc")

    # 独立同域标的池，禁止在缺少空间验证数据时断言晋级。
    extra = ["ORCL", "CRM", "ADBE", "CSCO", "QCOM", "TXN"]
    for j, sym in enumerate(extra):
        rows = []
        price = 100.0
        for i, bar in enumerate(panel["SPY"]):
            prev = price
            price *= 1.002 + 0.008 * _math.sin(i * 0.15 + j)
            rows.append(dict(t=bar["t"], o=prev, c=price, h=max(price, prev)*1.002,
                             l=min(price, prev)*0.998, v=1e6, qv=price*1e6))
        upsert_rich_bars("tradfi", sym, "1d", rows, db_path=db_path, source="yahoo_1d_bvc")

    disp = ResearchCentralDispatcher(base_dir=base, warehouse_path=db_path)
    r1 = disp.run_cycle_sync(market="tradfi", interval="1d", force_sync=False, use_llm=False, trigger="evo_g1")
    assert r1["ok"] is True
    assert r1["evolution"]["generation"] == 1
    assert r1["evolution"]["cross_market_blind"]["cross_market_passed"] is True
    wf = r1["cta_optimization"]["scientific_validation_gates"]["purged_walk_forward"]
    opt = r1["cta_optimization"]
    audit = opt["incremental_audit"]
    assert audit["status"] == "evaluated" and 0 < audit["factor_trials"] <= 15
    selected = opt["selected_recipe"]
    approved = audit["by_recipe"].get(selected["id"], {})
    assert selected["elite_factor_formulas"] == approved.get("kept", [])
    assert selected["elite_blend_weight"] == approved.get("blend", 0.0)
    assert opt["elite_injected_ids"] == [f["id"] for f in selected["elite_factor_formulas"]]
    assert len(wf["folds"]) == 5
    if not clear_trend:
        assert not wf["passed"] and wf["stitched_stress2x_sharpe"] < 0.20
        assert "FAILED_STRESS_2X_SLIPPAGE" in r1["evolution"]["scientific_gate_reasons"]
        assert not r1["evolution"]["promoted"]
        return
    assert wf["passed"]
    assert r1["evolution"]["promoted"] is True
    assert r1["evolution"]["champion"]["recipe"]["id"]
    assert r1["alt_factors"]["ok"] is True
    assert isinstance(r1["cta_optimization"].get("portfolio_risk_layer"), dict)
    assert isinstance(r1["cta_optimization"].get("orthogonal_carry_attribution"), dict)
    assert isinstance(r1["cta_optimization"].get("execution_optimization"), dict)
    assert len(r1["ai_audit"].get("red_team_interrogation", [])) == 5
    assert r1["cross_sectional"]["leader"] is not None
    assert "oos_ic" in r1["cross_sectional"]["leader"]

    # 第 2 轮同数据再跑不应盲目晋级，保持进化纪律
    r2 = disp.run_cycle_sync(market="tradfi", interval="1d", force_sync=False, use_llm=False, trigger="evo_g2")
    assert r2["ok"] is True
    assert r2["evolution"]["generation"] == 2
    assert r2["cta_optimization"]["incremental_audit"] == audit
    assert r2["evolution"]["promoted"] is False

    # HTTP 端点校验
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

        def _get(p: str) -> tuple[int, dict]:
            with opener.open(f"{root}{p}", timeout=10) as r:
                return r.status, json.loads(r.read().decode("utf-8"))

        def _post(p: str, body: dict) -> tuple[int, dict]:
            req = urllib.request.Request(
                f"{root}{p}",
                data=json.dumps(body).encode("utf-8"),
                method="POST",
                headers={"Content-Type": "application/json", "Origin": root, "X-PrismQuant-Token": srv.csrf_token},
            )
            try:
                with opener.open(req, timeout=25) as r:
                    return r.status, json.loads(r.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                raw = e.read().decode("utf-8", errors="replace")
                return e.code, (json.loads(raw) if raw.strip() else {"error": f"HTTP {e.code}"})

        st, sh0 = _get("/api/research/shadow/status")
        assert st == 200 and sh0["ok"] is True

        st, dep = _post("/api/research/shadow/deploy", {"market": "tradfi", "interval": "15m", "no_trade_band": 0.04, "mtf_trend_filter": True})
        assert st == 200 and dep["ok"] is True and dep["active"] is True

        st, stp = _post("/api/research/shadow/step", {})
        assert st == 200 and stp["ok"] is True and stp["step_count"] == 1

        st, tgl = _post("/api/research/shadow/toggle", {"active": False})
        assert st == 200 and tgl["ok"] is True and tgl["active"] is False

        st, rst = _post("/api/research/shadow/reset", {})
        assert st == 200 and rst["ok"] is True and rst["step_count"] == 0

        st, mnt = _post("/api/research/warehouse/maintain", {"max_agg_age_days": 7})
        assert st == 200 and mnt["ok"] is True
    finally:
        srv.shutdown()
        srv.server_close()
