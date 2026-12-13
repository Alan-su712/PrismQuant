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
