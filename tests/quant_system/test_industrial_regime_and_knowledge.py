"""L3 + L4 工业闭环测试：低频 Regime 防接飞刀守门人 + 本地知识库离线研究流水线 + 工业总览编排。"""

from __future__ import annotations

import math
from pathlib import Path

from quant_system.industrial.industrial_service import build_industrial_overview
from quant_system.industrial.knowledge_research import (
    ingest_note_and_research,
    list_knowledge_notes,
    run_vault_batch_audit,
)
from quant_system.industrial.regime_gate import evaluate_regime_gate, load_recent_regime_history


def test_regime_gate_blocks_falling_knife_in_crisis_and_allows_range(tmp_path: Path) -> None:
    """危机暴跌体制必须把均值回归/配对上限归零防接飞刀；震荡体制必须全速放行配对与慢盘 LP。"""
    vault = tmp_path / "vault"
    audit_log = tmp_path / "regime.jsonl"

    # 1) 构造 60 日暴跌 -18% 的危机行情
    crisis_bars = []
    px = 100.0
    for i in range(70):
        px *= 1.001 if i < 40 else 0.991
        crisis_bars.append({"close": round(px, 4)})

    rep_crisis = evaluate_regime_gate(
        crisis_bars,
        symbol="SPY",
        vault_dir=vault,
        audit_log_path=audit_log,
        record_audit=True,
    )
    assert rep_crisis["ok"] is True
    assert rep_crisis["regime"] == "CRISIS"
    assert rep_crisis["strategy_caps"]["pairs_stat_arb"] == 0.0
    assert rep_crisis["strategy_caps"]["cash_buffer_min"] >= 0.65
    assert len(rep_crisis["evidence"]) >= 1

    # 2) 构造低波动横盘震荡行情
    range_bars = [{"close": round(100.0 + 1.2 * math.sin(i * 0.7), 4)} for i in range(70)]
    rep_range = evaluate_regime_gate(
        range_bars,
        symbol="SPY",
        vault_dir=vault,
        audit_log_path=audit_log,
        record_audit=True,
    )
    assert rep_range["ok"] is True
    assert rep_range["regime"] == "RANGE"
    assert rep_range["strategy_caps"]["pairs_stat_arb"] == 1.0
    assert rep_range["strategy_caps"]["slow_lp_maker"] == 1.0

    # 验证审计日志真实落盘 2 条可证伪记录
    hist = load_recent_regime_history(audit_log, limit=10)
    assert len(hist) == 2
    assert hist[0]["regime"] == "CRISIS"
    assert hist[1]["regime"] == "RANGE"


def test_knowledge_vault_ingest_runs_four_layer_meatgrinder(tmp_path: Path) -> None:
    """写入本地知识库笔记后应自动过 AST + Prefix + OOS/DSR + Latency 四重绞肉机并登记假设台账。"""
    vault = tmp_path / "vault"
    reg_path = tmp_path / "hyp.json"
    mem_path = tmp_path / "mem.jsonl"

    # 首次列出应自动预置 3 份经典中文种子研报卡片
    initial_notes = list_knowledge_notes(vault)
    assert len(initial_notes) == 3

    res = ingest_note_and_research(
        title="双均线趋势过滤波动率测试笔记",
        content="结合海龟趋势通道与低波动率过滤，在日线级别过滤震荡假突破并观察 500ms 延迟衰减。",
        domain="tradfi",
        vault_dir=vault,
        registry_path=reg_path,
        memory_path=mem_path,
        allow_network=False,
        use_subprocess_sandbox=False,
    )
    assert res["ok"] is True
    assert res["note"]["domain"] == "tradfi"
    assert res["latency_verdict"] is not None
    assert res["registry_record"] is not None
    assert len(list_knowledge_notes(vault)) == 4

    batch = run_vault_batch_audit(vault_dir=vault, limit=4)
    assert batch["ok"] is True
    assert batch["audited_count"] == 4


def test_industrial_overview_integrates_l2_l3_l4_cleanly(tmp_path: Path) -> None:
    """统一门面应零网络错误拼装 L2(延迟+海龟+配对+Ensemble) + L3(知识库) + L4(Regime)。"""
    ov = build_industrial_overview(
        vault_dir=tmp_path / "vault",
        audit_log_path=tmp_path / "regime.jsonl",
        record_regime_audit=True,
    )
    assert ov["ok"] is True
    assert ov["l2_latency_gate"]["ok"] is True
    assert ov["l2_turtle_cta"]["ok"] is True
    assert ov["l2_pairs_stat_arb"]["ok"] is True
    assert ov["l2_ensemble"]["ok"] is True
    assert ov["l3_knowledge_research"]["ok"] is True
    assert ov["l4_regime_gate"]["ok"] is True
    assert ov["l4_regime_gate"]["regime"] in {"RANGE", "TREND_UP", "TREND_DOWN", "CRISIS"}
    assert len(ov["l4_regime_history"]) == 1


def test_industrial_dashboard_api_endpoints_and_csrf(tmp_path: Path) -> None:
    """端到端 HTTP 检验：GET 总览 200、缺 CSRF 写接口 403、带 CSRF 执行审计与笔记入库 200。"""
    import json
    import threading
    import urllib.error
    import urllib.request

    from quant_system.dashboard.server import create_server

    srv = create_server(
        host="127.0.0.1",
        port=0,
        runtime_config_path=tmp_path / "rt.json",
        enable_background_feeds=False,
    )
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        # 1) GET /api/industrial/overview
        with opener.open(f"http://127.0.0.1:{port}/api/industrial/overview?latency_ms=500", timeout=15) as r:
            assert r.status == 200
            ov = json.loads(r.read().decode("utf-8"))
        assert ov["ok"] is True
        assert ov["l2_latency_gate"]["ok"] is True
        assert ov["l2_ensemble"]["ok"] is True
        assert ov["l4_regime_gate"]["ok"] is True

        # 2) 无 CSRF Token 的 POST 必须被拦截（403）
        bad_req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/industrial/run-audit",
            data=json.dumps({"latency_ms": 500}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            opener.open(bad_req, timeout=10)
            raise AssertionError("missing CSRF should return 403")
        except urllib.error.HTTPError as err:
            assert err.code == 403

        # 3) 带 CSRF Token + 同源 Origin 的 POST /api/industrial/run-audit 应成功
        base = f"http://127.0.0.1:{port}"
        ok_req = urllib.request.Request(
            f"{base}/api/industrial/run-audit",
            data=json.dumps({"latency_ms": 500}).encode("utf-8"),
            headers={"Content-Type": "application/json", "X-PrismQuant-Token": srv.csrf_token, "Origin": base},
            method="POST",
        )
        with opener.open(ok_req, timeout=15) as r:
            assert r.status == 200
            res = json.loads(r.read().decode("utf-8"))
        assert res["ok"] is True

        # 4) 带 CSRF Token + 同源 Origin 的 POST /api/industrial/ingest-note 空内容应优雅返回 400
        empty_req = urllib.request.Request(
            f"{base}/api/industrial/ingest-note",
            data=json.dumps({"title": "空测试", "content": ""}).encode("utf-8"),
            headers={"Content-Type": "application/json", "X-PrismQuant-Token": srv.csrf_token, "Origin": base},
            method="POST",
        )
        try:
            opener.open(empty_req, timeout=10)
            raise AssertionError("empty content should return 400")
        except urllib.error.HTTPError as err:
            assert err.code == 400
    finally:
        srv.shutdown()
        srv.server_close()
