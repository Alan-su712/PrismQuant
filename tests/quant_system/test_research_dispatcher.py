"""AI 中央科研调度台 (ResearchCentralDispatcher) 单元测试与 HTTP 路由验收。"""

from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from quant_system.dashboard.server import create_server
from quant_system.research_os.ai_central_dispatcher import ResearchCentralDispatcher
from quant_system.research_os.data_warehouse import generate_correlated_universe_benchmark, upsert_rich_bars
from quant_system.research_os.footprint_engine import (
    generate_deterministic_tick_benchmark,
    upsert_agg_trades_to_warehouse,
)


def _seed_tmp_warehouse(db_path: Path, market: str = "tradfi") -> None:
    syms = ["SPY", "QQQ", "NVDA", "AAPL", "MSFT", "AMZN"] if market == "tradfi" else ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT", "LINKUSDT"]
    panel = generate_correlated_universe_benchmark(syms, interval="15m", count=420)
    for sym, bars in panel.items():
        upsert_rich_bars(market, sym, "15m", bars, db_path=db_path, source="schwab_1m_yahoo_5m_bvc" if market == "tradfi" else "binance_vision_rich")
    anchor = syms[0]
    upsert_agg_trades_to_warehouse(
        anchor,
        generate_deterministic_tick_benchmark(anchor, count=600),
        source="test_seed",
        db_path=db_path,
    )


def test_ai_central_dispatcher_7_stage_cycle_and_config_persistence(tmp_path: Path) -> None:
    base = tmp_path / "ros"
    db_path = base / "market_warehouse.duckdb"
    _seed_tmp_warehouse(db_path, market="tradfi")

    disp = ResearchCentralDispatcher(
        base_dir=base,
        warehouse_path=db_path,
        saved_runs_path=base / "saved_runs.json",
        saved_runs_lock=base / "saved_runs.lock",
        proposals_path=tmp_path / "proposals.json",
    )

    cfg = disp.update_config({"auto_enabled": False, "market_mode": "tradfi", "cycle_minutes": 30, "auto_sync_if_stale": False, "use_llm": False})
    assert cfg["market_mode"] == "tradfi" and cfg["cycle_minutes"] == 30

    rep = disp.run_cycle_sync(market="tradfi", interval="15m", force_sync=False, use_llm=False, trigger="unit_test")
    assert rep["ok"] is True
    assert rep["market"] == "tradfi"
    assert len(rep["stages"]) == 7
    assert all(s["status"] in {"done", "warn"} for s in rep["stages"])
    assert rep["cross_sectional"]["leader"]["factor_id"]
    assert rep["cta_optimization"]["selected_recipe"]["id"]
    assert len(rep["cta_optimization"]["leaderboard"]) >= 4
    assert rep["ai_audit"]["grade"] in {"PASS", "CAUTION", "REJECT"}

    # 状态与历史台账应持久化，重新实例化仍能读到
    disp2 = ResearchCentralDispatcher(base_dir=base, warehouse_path=db_path)
    st2 = disp2.get_status()
    assert st2["ok"] is True
    assert st2["config"]["cycle_minutes"] == 30
    assert st2["latest_report"]["run_id"] == rep["run_id"]
    assert len(st2["history"]) >= 1


def test_ai_central_dispatcher_http_endpoints(tmp_path: Path) -> None:
    base = tmp_path / "research_os"
    _seed_tmp_warehouse(base / "market_warehouse.duckdb", market="tradfi")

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
                with opener.open(req, timeout=20) as r:
                    return r.status, json.loads(r.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                raw = e.read().decode("utf-8", errors="replace")
                return e.code, (json.loads(raw) if raw.strip() else {"error": f"HTTP {e.code}"})

        st, d_cfg = _post("/api/research/dispatcher/config", {"auto_enabled": False, "market_mode": "tradfi", "cycle_minutes": 45, "auto_sync_if_stale": False, "use_llm": False})
        assert st == 200 and d_cfg["ok"] is True and d_cfg["config"]["cycle_minutes"] == 45

        st, run_res = _post("/api/research/dispatcher/run-now", {"market": "tradfi", "interval": "15m", "force_sync": False, "use_llm": False})
        assert st == 200 and run_res["ok"] is True and run_res["run_id"]

        # 轮询等待异步 7 步完成（兼容无 numba 的 2-vCPU CI 容器）
        done_rep = None
        last_cur: dict = {}
        deadline = time.monotonic() + 75.0
        while time.monotonic() < deadline:
            st, cur = _get("/api/research/dispatcher/status")
            assert st == 200 and cur["ok"] is True
            last_cur = cur
            if not cur["running"] and cur.get("latest_report"):
                done_rep = cur["latest_report"]
                break
            time.sleep(0.25)
        assert done_rep is not None, f"dispatcher timed out: running={last_cur.get('running')} stage={last_cur.get('current_stage')}"
        assert done_rep["ok"] is True and len(done_rep["stages"]) == 7
    finally:
        srv.shutdown()
        srv.server_close()


def test_cross_sectional_in_sample_orientation_and_same_domain_blind_gate(tmp_path: Path) -> None:
    import numpy as np

    from quant_system.research_os.ai_central_dispatcher import ResearchCentralDispatcher
    from quant_system.research_os.cross_sectional import run_cross_sectional_momentum_analysis
    from quant_system.research_os.cta_engine import run_cross_market_blind_validation
    from quant_system.research_os.data_warehouse import generate_correlated_universe_benchmark

    # 1) 调度台默认低摩擦主场周期为 1h
    disp = ResearchCentralDispatcher(
        base_dir=tmp_path / "ros",
        warehouse_path=tmp_path / "wh.duckdb",
        proposals_path=tmp_path / "prop.json",
    )
    assert disp.get_status()["config"]["interval"] == "1h"

    # 2) 构造真实可执行的多期均值回归（Ornstein-Uhlenbeck 反转）多标的序列：
    #    修复 P0-3 消除同收盘前视后，t-1 信号在 close[t] 成交赚取 [t, t+h] 收益（最小滞后 2 bar）；
    #    原测试用一阶 AR(1) (-0.55) 仅在 lag=1 为负而 lag=2 为正 (+0.3025)，依赖旧同收盘前视假设。
    #    改用跨期价格均值回归过程，验证无前视执行下样本内 80% 仍能正确识别为 reversal 且 OOS 定向转正。
    rng = np.random.default_rng(7)
    n_bars = 240
    t0 = 1730000000
    rev_panel: dict[str, list[dict]] = {}
    for idx, sym in enumerate(["AAA", "BBB", "CCC", "DDD", "EEE", "FFF", "GGG", "HHH"]):
        anchor = 100.0 + idx * 5.0
        px = anchor
        rows = []
        for t in range(n_bars):
            # 多期均值回归：价格高于锚点越多，未来连续多期越倾向回落，且买压与短期偏离同向
            dev = (px - anchor) / anchor
            shock = float(rng.normal(0.0, 0.014))
            ret = float(np.clip(-0.22 * dev + shock, -0.06, 0.06))
            o = px
            c = max(5.0, o * (1.0 + ret))
            h = max(o, c) * 1.003
            l = min(o, c) * 0.997
            v = 10_000.0 * (1.0 + abs(ret) * 40.0)
            # 追高散户买盘在价格偏高时拥挤，随后多期均值回归回吐
            buy_p = float(np.clip(0.50 + 3.0 * ((c - anchor) / anchor), 0.15, 0.85))
            tbv = v * buy_p
            rows.append({
                "t": t0 + t * 900,
                "o": o,
                "h": h,
                "l": l,
                "c": c,
                "v": v,
                "qv": v * c,
                "n": 120,
                "tbv": tbv,
                "tbqv": tbv * c,
                "oi": 18.0,
                "oi_usd": 1000.0,
                "funding_rate": 0.0001,
                "taker_ls_ratio": 1.0,
            })
            px = c
        rev_panel[sym] = rows

    cs = run_cross_sectional_momentum_analysis(rev_panel, factor_id="orderflow_momentum", interval="15m", forward_horizon=2)
    assert cs["ok"] is True
    lb_by_id = {r["id"]: r for r in cs["leaderboard"]}
    assert "direction" in lb_by_id["orderflow_momentum"]
    assert "raw_is_mean_ic" in lb_by_id["orderflow_momentum"]
    # 强负自相关下样本内原始 IC 应为负，自动识别为 reversal 且定向后 OOS IC 转正
    assert lb_by_id["orderflow_momentum"]["raw_is_mean_ic"] < 0.0
    assert lb_by_id["orderflow_momentum"]["direction"] == "reversal"
    assert lb_by_id["orderflow_momentum"]["direction_sign"] == -1
    assert lb_by_id["orderflow_momentum"]["oos_mean_ic"] > 0.0

    # 3) 校验同域跨池盲测 (is_hard_gate=True) vs 跨资产参考 (is_hard_gate=False)
    p1 = generate_correlated_universe_benchmark(symbols=["S1", "S2", "S3", "S4", "S5", "S6"], interval="1h", count=260)
    p2 = generate_correlated_universe_benchmark(symbols=["T1", "T2", "T3", "T4", "T5", "T6"], interval="1h", count=260)
    same_res = run_cross_market_blind_validation(
        p1, p2, source_market="tradfi", target_market="tradfi", interval="1h", validation_scope="same_domain_out_of_pool"
    )
    assert same_res["ok"] is True
    assert same_res["validation_scope"] == "same_domain_out_of_pool"
    assert same_res["is_hard_gate"] is True

    ref_res = run_cross_market_blind_validation(
        p1, p2, source_market="tradfi", target_market="crypto", interval="1h", validation_scope="cross_asset_reference"
    )
    assert ref_res["ok"] is True
    assert ref_res["validation_scope"] == "cross_asset_reference"
    assert ref_res["is_hard_gate"] is False

