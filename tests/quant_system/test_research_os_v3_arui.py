"""Research OS v3 (阿瑞逐字稿深度精读 4 项硬核升级) 端到端测试。

覆盖：
1. 逐笔 aggTrades Footprint 足迹矩阵、底部/顶部扫止损检测与前后时段 Value Area 价值区偏移；
2. 因子体检新增自相关修正 Neff t-stat、Q1-Q5 上涨概率单调性、以及防泄漏 TimeSeriesSplit+Embargo 树模型评估候选因子库；
3. 纯数学多资产 CTA 三级递进（Tier 1 裸信号 -> Tier 2 数学风险桥 -> Tier 3 实盘仿真）与 BTC 单跑 vs 非 BTC vs 联合全池对照；
4. HTTP 路由 POST /api/research/footprint 与 POST /api/research/factor/tree-eval 实跑校验。
"""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from pathlib import Path

from quant_system.dashboard.server import create_server
from quant_system.research_os.cta_engine import run_pure_math_cta_pipeline
from quant_system.research_os.data_warehouse import (
    _aggregate_bvc_subbars,
    _enrich_tradfi_macro_fields,
    assess_data_richness,
    generate_correlated_universe_benchmark,
)
from quant_system.research_os.factor_lab import evaluate_factor_expression, evaluate_factor_library_with_tree
from quant_system.research_os.footprint_engine import (
    build_footprint_and_va_migration,
    generate_deterministic_tick_benchmark,
    load_agg_trades_from_warehouse,
    run_footprint_analysis_service,
    upsert_agg_trades_to_warehouse,
)


def test_footprint_va_migration_and_duckdb_persistence(tmp_path: Path) -> None:
    db_path = tmp_path / "ticks.duckdb"
    # 构造带清晰上移趋势与底部止损扫单的逐笔成交序列
    trades = []
    base_ts = 1_700_000_000_000
    for i in range(600):
        # 前半段围绕 100.0，后半段价值区明显上移到 102.5
        center = 100.0 if i < 300 else 102.5
        px = center + ((i % 7) - 3) * 0.08
        is_buyer_maker = (i % 5 == 0) if i >= 300 else (i % 2 == 0)
        qty = 2.5 if i >= 300 else 1.2
        trades.append({
            "agg_id": i + 1,
            "ts_ms": base_ts + i * 2500,
            "price": round(px, 4),
            "qty": qty,
            "quote_qty": round(px * qty, 2),
            "is_buyer_maker": is_buyer_maker,
        })

    # 落盘 DuckDB 并回读验证
    written = upsert_agg_trades_to_warehouse("BTCUSDT", trades, source="unit_test_ticks", db_path=db_path)
    assert written == 600
    loaded = load_agg_trades_from_warehouse("BTCUSDT", limit=1000, db_path=db_path)
    assert len(loaded) == 600
    assert loaded[0]["agg_id"] == 1 and loaded[-1]["agg_id"] == 600

    res = build_footprint_and_va_migration(loaded, num_bars=12, price_levels=14, source="unit_test_ticks")
    assert res["ok"] is True
    assert res["is_real_ticks"] is False and res["data_kind"] == "unverified"
    assert len(res["footprint_bars"]) == 12
    assert res["va_migration"]["direction"] == "up_shift"
    assert res["va_migration"]["poc_shift_bps"] > 50.0
    assert res["va_migration"]["late"]["poc"] > res["va_migration"]["early"]["poc"]
    # 验证每个 Footprint 柱的 cells 与单柱 POC 完整
    for bar in res["footprint_bars"]:
        assert bar["cells"]
        assert any(c["is_poc"] for c in bar["cells"])

    # 验证离线回退不伪装成真实逐笔
    offline = run_footprint_analysis_service(
        symbol="ETHUSDT",
        limit=400,
        num_bars=10,
        force_fetch=True,
        db_path=db_path,
        http_get_json=lambda _u, _t: (_ for _ in ()).throw(RuntimeError("offline")),
    )
    assert offline["ok"] is True
    assert offline["is_real_ticks"] is False
    assert offline["source"] == "offline_tick_benchmark"
    assert len(generate_deterministic_tick_benchmark("ETHUSDT", count=300)) == 300


def test_factor_lab_neff_hit_rate_and_factor_library_tree() -> None:
    panel = generate_correlated_universe_benchmark(["BTCUSDT"], interval="15m", count=600)
    candles = panel["BTCUSDT"]

    ev = evaluate_factor_expression(
        candles,
        "ts_zscore(ts_ema(orderflow_imbalance, 6), 20)",
        forward_horizon=4,
        rolling_window=40,
        interval="15m",
    )
    assert ev["ok"] is True
    m = ev["metrics"]
    for key in ("neff_samples", "neff_t_stat", "hit_rate_monotonicity", "q5_q1_hit_spread_pct"):
        assert key in m
    assert m["neff_samples"] >= 6.0
    assert len(ev["quantiles"]) == 5
    for q in ev["quantiles"]:
        assert 0.0 <= q["win_rate_pct"] <= 100.0

    tree = evaluate_factor_library_with_tree(candles, forward_horizon=4, n_splits=4)
    assert tree["ok"] is True
    assert tree["factor_count"] >= 4
    assert tree["folds"] >= 3
    assert tree["embargo_bars"] >= 4
    assert len(tree["ranking"]) == tree["factor_count"]
    assert "nonlinear_gain" in tree
    assert "tree_combo_oos_rank_ic" in tree


def test_cta_three_tier_math_bridge_and_btc_vs_universe_benchmark() -> None:
    panel = generate_correlated_universe_benchmark(
        ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT", "LINKUSDT"],
        interval="15m",
        count=650,
    )
    res = run_pure_math_cta_pipeline(panel, market="crypto", interval="15m", top_k=2, rebalance_bars=6)
    assert res["ok"] is True
    assert res["anchor_symbol"] == "BTCUSDT"

    tb = res["three_tier_bridge"]
    for tier_key in ("tier1_raw_strategy", "tier2_math_risk_bridge", "tier3_hifi_simulation"):
        assert tier_key in tb
        assert "full" in tb[tier_key] and "oos_20" in tb[tier_key]
    assert "dd_reduction_by_bridge_pct" in tb
    assert "turnover_reduction_by_bridge_pct" in tb

    # 三条净值曲线齐备
    assert res["curves"]
    c0 = res["curves"][0]
    assert "fast_eq" in c0 and "bridge_eq" in c0 and "hifi_eq" in c0

    # BTC 单跑 vs 非 BTC vs 联合全池 3 组实证对照
    bb = res["btc_vs_universe_benchmark"]
    assert bb["anchor_symbol"] == "BTCUSDT"
    row_ids = [r["id"] for r in bb["rows"]]
    assert row_ids == ["anchor_solo", "non_anchor_multi", "joint_cs_cta"]
    assert bb["rows"][0]["assets"] == 1
    assert bb["rows"][1]["assets"] == 5
    assert bb["rows"][2]["assets"] == 6


def test_research_os_v3_http_endpoints(tmp_path: Path) -> None:
    srv = create_server(
        "127.0.0.1",
        0,
        status_path=tmp_path / "status.json",
        paper_ledger_path=tmp_path / "paper.json",
        live_ledger_path=tmp_path / "live.json",
        runtime_config_path=tmp_path / "cfg.json",
        secrets_path=tmp_path / "sec.bin",
    )
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{srv.server_port}"
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

        def _post(p: str, body: dict) -> tuple[int, dict]:
            req = urllib.request.Request(
                f"{base}{p}",
                data=json.dumps(body).encode("utf-8"),
                method="POST",
                headers={"Content-Type": "application/json", "Origin": base, "X-PrismQuant-Token": srv.csrf_token},
            )
            try:
                with opener.open(req, timeout=25) as r:
                    return r.status, json.loads(r.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                raw = e.read().decode("utf-8", errors="replace")
                return e.code, (json.loads(raw) if raw.strip() else {"error": f"HTTP {e.code}"})

        st, fp = _post("/api/research/footprint", {"symbol": "BTCUSDT", "limit": 600, "num_bars": 12, "force_fetch": False})
        assert st == 200 and fp["ok"] is True
        assert len(fp["footprint_bars"]) >= 6
        assert "va_migration" in fp

        st, ft = _post("/api/research/factor/tree-eval", {"market": "crypto", "symbol": "BTCUSDT", "interval": "15m", "limit": 500})
        assert st == 200 and ft["ok"] is True
        assert ft["factor_count"] >= 4 and len(ft["ranking"]) == ft["factor_count"]
    finally:
        srv.shutdown()
        srv.server_close()


def test_tradfi_bvc_orderflow_macro_l3_and_footprint() -> None:
    # 构造 4,200 根美股 5m 高频子柱 -> 聚合成 1,400 根 15m 美股富 K 线 + 因果对齐 VIX/TNX
    base_ts = 1_710_000_000
    sub_5m = []
    px = 500.0
    for i in range(4200):
        delta = 0.25 if (i % 3 != 0) else -0.20
        o = px
        c = max(100.0, px + delta)
        h = max(o, c) + 0.15
        l = min(o, c) - 0.12
        px = c
        sub_5m.append({"t": base_ts + i * 300, "o": o, "h": h, "l": l, "c": c, "v": 15000.0 + (i % 10) * 800.0})

    bars_15m = _aggregate_bvc_subbars(sub_5m, "15m", source="schwab_1m_yahoo_5m_bvc")
    assert len(bars_15m) == 1400
    assert all(b["tbv"] > 0 and b["n"] > 0 for b in bars_15m)

    vix_pts = [(base_ts + i * 900, 16.5 + (i % 20) * 0.15) for i in range(1400)]
    tnx_pts = [(base_ts + i * 900, 4.25 + (i % 15) * 0.01) for i in range(1400)]
    enriched = _enrich_tradfi_macro_fields(bars_15m, vix_pts, tnx_pts)
    rich = assess_data_richness(enriched, interval="15m", market="tradfi")
    assert rich["level"] == "L3_FULL_MICROSTRUCTURE"
    assert rich["is_naked_k"] is False
    assert rich["sample_adequate"] is True
    assert rich["warning_cn"] == ""
    assert "美股" in rich["label_cn"]


def test_factor_lab_4d_diagnostics_and_clean_copy() -> None:
    """Verify risk_layer, lifecycle, correlation_profile & recommendation are populated with clean institutional copy."""
    from quant_system.research_os.factor_lab import PRESET_FACTORS

    panel = generate_correlated_universe_benchmark(["BTCUSDT"], interval="15m", count=600)
    candles = panel["BTCUSDT"]

    ev = evaluate_factor_expression(
        candles,
        "ts_zscore(ts_ema(orderflow_imbalance, 6), 20)",
        forward_horizon=4,
        rolling_window=40,
        interval="15m",
    )
    assert ev["ok"] is True
    for block in ("risk_layer", "lifecycle", "correlation_profile", "recommendation"):
        assert block in ev and isinstance(ev[block], dict), f"missing {block}"

    risk = ev["risk_layer"]
    assert risk["risk_grade"] in {"low", "medium", "high"}
    assert risk["estimated_turnover_pct"] > 0.0
    assert risk["max_ic_drawdown"] >= 0.0

    life = ev["lifecycle"]
    assert life["stage"] in {"incubating", "crowded", "promoted", "decaying", "retired"}
    assert life["half_life_bars"] >= 0.5
    assert set(life["gates"].keys()) == {"abs_ic_pass", "neff_t_pass", "decay_pass", "mono_pass"}

    cp = ev["correlation_profile"]
    assert 0.0 <= cp["orthogonality_score"] <= 100.0
    assert len(cp["peers"]) >= 4

    rec = ev["recommendation"]
    assert rec["tier"] in {"S", "A", "B", "C", "D"}
    assert 0.0 <= rec["quality_score"] <= 100.0
    assert rec["action_code"] in {"deploy_candidate", "orthogonalize_first", "shadow_watch", "reject_noise"}

    tree = evaluate_factor_library_with_tree(candles, forward_horizon=4, n_splits=4)
    assert tree["ok"] is True
    assert "阿瑞" not in str(tree.get("note_cn", ""))
    for p in PRESET_FACTORS:
        assert "阿瑞" not in str(p.get("name_cn", ""))


def test_footprint_bursty_trades_fallback_to_trade_bars() -> None:
    """回归：当 600 笔高频成交挤在 2 秒内 3~4 个时间戳脉冲时，自动切换等笔数 Trade Bars，避免足迹柱塌缩为 <6 根。"""
    burst_ts = [1_797_369_729_000, 1_797_369_730_400, 1_797_369_730_900, 1_797_369_731_000]
    trades = []
    for i in range(600):
        ts_ms = burst_ts[0] if i < 150 else (burst_ts[1] if i < 300 else (burst_ts[2] if i < 450 else burst_ts[3]))
        px = 45230.0 + (i % 15) * 0.5
        trades.append({
            "agg_id": i + 1,
            "ts_ms": ts_ms,
            "price": px,
            "qty": 0.25,
            "quote_qty": px * 0.25,
            "is_buyer_maker": bool(i % 2),
        })
    res = build_footprint_and_va_migration(trades, num_bars=12, price_levels=16)
    assert res["ok"] is True
    assert len(res["footprint_bars"]) == 12
    assert sum(int(b["trade_count"]) for b in res["footprint_bars"]) == 600


