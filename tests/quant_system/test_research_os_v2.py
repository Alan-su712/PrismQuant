"""PrismQuant Research OS 2.0 专项测试：非裸K富数据仓、截面×动量双轨、纯数学 CTA 80/20 盲测与 LLM 只读审稿官。"""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from pathlib import Path

from quant_system.dashboard.server import create_server
from quant_system.research_os.cross_sectional import CS_FACTOR_SPECS, run_cross_sectional_momentum_analysis
from quant_system.research_os.cta_engine import run_pure_math_cta_pipeline
from quant_system.research_os.data_warehouse import (
    assess_data_richness,
    generate_correlated_universe_benchmark,
    get_warehouse_status,
    load_rich_bars_from_warehouse,
    split_in_out_sample,
    upsert_rich_bars,
)
from quant_system.research_os.llm_analyst import diagnose_research_snapshot


def test_duckdb_rich_warehouse_and_naked_k_gate(tmp_path: Path) -> None:
    db = tmp_path / "warehouse.duckdb"
    panel = generate_correlated_universe_benchmark(["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT"], interval="15m", count=1600)

    # 1. 富数据应评为 L3（含真实 tbv/trades/oi/funding 且 >= 1500 根）
    rich_l3 = assess_data_richness(panel["BTCUSDT"], interval="15m")
    assert rich_l3["level"] == "L3_FULL_MICROSTRUCTURE"
    assert rich_l3["is_naked_k"] is False
    assert rich_l3["sample_adequate"] is True
    assert rich_l3["warning_cn"] == ""

    # 2. 裸 K（丢弃 tbv/trades/oi/funding）必须触发 L1 警告
    naked = [{"t": b["t"], "o": b["o"], "h": b["h"], "l": b["l"], "c": b["c"], "v": b["v"]} for b in panel["BTCUSDT"][:300]]
    rich_l1 = assess_data_richness(naked, interval="15m")
    assert rich_l1["level"] == "L1_NAKED_OHLCV"
    assert rich_l1["is_naked_k"] is True
    assert rich_l1["sample_adequate"] is False
    assert "裸" in rich_l1["warning_cn"]

    # 3. 写入并读回 DuckDB 仓
    for sym, bars in panel.items():
        res = upsert_rich_bars("crypto", sym, "15m", bars, db_path=db, source="test_rich")
        assert res["ok"] is True and res["total_bars"] == 1600

    loaded = load_rich_bars_from_warehouse("crypto", "BTCUSDT", "15m", limit=1600, db_path=db)
    assert len(loaded) == 1600
    assert loaded[-1]["tbv"] > 0 and loaded[-1]["oi"] > 0 and loaded[-1]["n"] > 0

    st = get_warehouse_status(market="crypto", interval="15m", db_path=db)
    assert st["ok"] is True and st["symbol_count"] == 4 and st["total_rows"] == 6400

    # 4. 80/20 严格时间切分无重叠
    in_s, oos = split_in_out_sample(loaded, oos_ratio=0.20)
    assert len(in_s) == 1280 and len(oos) == 320
    assert in_s[-1]["t"] < oos[0]["t"]


def test_cross_sectional_momentum_and_pure_math_cta_oos() -> None:
    syms = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT", "DOGEUSDT", "ADAUSDT", "AVAXUSDT"]
    panel = generate_correlated_universe_benchmark(syms, interval="15m", count=1000)

    cs = run_cross_sectional_momentum_analysis(panel, factor_id="csmom_vol_adj", forward_horizon=8, interval="15m")
    assert cs["ok"] is True
    assert cs["universe_size"] == 8
    assert len(cs["leaderboard"]) == len(CS_FACTOR_SPECS)
    assert len(cs["latest_ranking"]) == 8
    assert len(cs["curves"]) > 20
    assert any(c["is_oos"] for c in cs["curves"])
    assert any(not c["is_oos"] for c in cs["curves"])

    cta = run_pure_math_cta_pipeline(panel, market="crypto", interval="15m", top_k=3, rebalance_bars=6, oos_ratio=0.20)
    assert cta["ok"] is True
    assert cta["in_sample_bars"] > 500 and cta["oos_bars"] >= 180
    assert "sharpe" in cta["stage_b_in_sample_80"]
    assert "sharpe" in cta["stage_b_oos_20"]
    assert len(cta["cost_breakdown"]) == 3
    assert len(cta["regime_breakdown"]) == 4

    # LLM 审稿官在离线/rule_fallback 模式下返回结构化中文诊断书
    diag = diagnose_research_snapshot(
        {
            "market": "crypto",
            "interval": "15m",
            "data_richness": assess_data_richness(panel["BTCUSDT"], interval="15m"),
            "cross_sectional_summary": cs["summary"],
            "cta_summary": cta,
        },
        use_llm=False,
    )
    assert diag["ok"] is True
    assert diag["mode"] == "rule_fallback"
    assert diag["report"]["grade"] in {"PASS", "CAUTION", "REJECT"}
    assert len(diag["report"]["next_math_hypotheses"]) >= 3


def test_research_os_v2_http_endpoints(tmp_path: Path) -> None:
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

        def _get(p: str) -> tuple[int, dict]:
            with urllib.request.urlopen(f"{base}{p}", timeout=10) as r:
                return r.status, json.loads(r.read().decode("utf-8"))

        def _post(p: str, body: dict) -> tuple[int, dict]:
            req = urllib.request.Request(
                f"{base}{p}",
                data=json.dumps(body).encode("utf-8"),
                method="POST",
                headers={"Content-Type": "application/json", "Origin": base, "X-PrismQuant-Token": srv.csrf_token},
            )
            try:
                with urllib.request.urlopen(req, timeout=20) as r:
                    return r.status, json.loads(r.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                return e.code, json.loads(e.read().decode("utf-8"))

        st, wh = _get("/api/research/warehouse/status")
        assert st == 200 and wh["ok"] is True

        st, cs = _post("/api/research/cross-sectional", {"market": "crypto", "interval": "15m", "limit": 600, "factor_id": "orderflow_momentum"})
        assert st == 200 and cs["ok"] is True and cs["universe_size"] >= 4

        st, cta = _post("/api/research/cta/run", {"market": "crypto", "interval": "15m", "limit": 600, "top_k": 3})
        assert st == 200 and cta["ok"] is True and cta["oos_bars"] >= 100

        st, diag = _post(
            "/api/research/llm/diagnose",
            {
                "market": "crypto",
                "interval": "15m",
                "data_richness": cta["data_meta"]["richness"],
                "cross_sectional_summary": cs["summary"],
                "cta_summary": cta,
                "use_llm": False,
            },
        )
        assert st == 200 and diag["ok"] is True and diag["report"]["headline"]
    finally:
        srv.shutdown()
        srv.server_close()
