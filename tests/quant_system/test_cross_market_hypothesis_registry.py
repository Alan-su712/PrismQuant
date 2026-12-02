"""跨市场假设演化引擎（HypothesisRegistry + 子进程隔离沙盒 + Benchmark Zoo + DSR）对抗性单测。"""

from __future__ import annotations

import json
import os
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from quant_system.__main__ import main as cli_main
from quant_system.dashboard.autopilot_orchestrator import AutopilotOrchestrator
from quant_system.dashboard.server import create_server
from quant_system.prism_mind.hypothesis_registry import (
    STATUS_AUDIT_FAILED,
    STATUS_DECAYED_RETIRED,
    STATUS_PROMOTED,
    HypothesisRegistry,
)
from quant_system.prism_mind.mcp_bridge import dispatch_mcp_tool
from quant_system.prism_mind.memory import EpisodicReflectionMemory
from quant_system.prism_mind.strategy_forge import (
    _sanitized_sandbox_env,
    execute_batches_in_isolated_sandbox,
    forge_and_audit_strategy,
)


def _make_bars_from_returns(rets: list[float], base: float = 100.0) -> list[dict[str, float]]:
    bars: list[dict[str, float]] = []
    px = base
    for r in rets:
        op = px
        cl = max(1.0, op * (1.0 + r))
        bars.append({
            "open": round(op, 4),
            "high": round(max(op, cl) * 1.002, 4),
            "low": round(min(op, cl) * 0.998, 4),
            "close": round(cl, 4),
            "volume": 1000.0,
        })
        px = cl
    return bars


def test_isolated_subprocess_sandbox_blocks_secrets_and_infinite_loops(monkeypatch) -> None:
    monkeypatch.setenv("TEST_BINANCE_API_KEY", "SUPER_SECRET_123")
    monkeypatch.setenv("PRISM_VAULT_PASSWORD", "DO_NOT_LEAK")
    env = _sanitized_sandbox_env()
    assert "TEST_BINANCE_API_KEY" not in env
    assert "PRISM_VAULT_PASSWORD" not in env

    # 恶意导入 os 被 AST 静态拦截
    bad_import = """
import os
def generate_signals(bars):
    return [1 for _ in bars]
"""
    with pytest.raises(ValueError, match="AST audit rejected"):
        execute_batches_in_isolated_sandbox(bad_import, [[{"close": 100.0}]])

    # 合法 AST 但含死循环炸弹 -> 子进程隔离超时强杀
    loop_bomb = """
def generate_signals(bars):
    while True:
        pass
"""
    with pytest.raises(TimeoutError, match="timed out"):
        execute_batches_in_isolated_sandbox(loop_bomb, [[{"close": 100.0}]], timeout_sec=1.2)


def test_sneaky_lookahead_strategy_rejected_by_prefix_invariance_in_registry(tmp_path: Path) -> None:
    sneaky_code = """
def generate_signals(bars):
    # 绕过静态 AST 关键字检查，但偷看序列最后一根未来 K 线收盘价
    final_close = float(bars[-1]["close"])
    out = []
    for b in bars:
        out.append(1 if float(b["close"]) < final_close else -1)
    return out
"""
    reg = HypothesisRegistry(
        path=tmp_path / "hyp.json",
        memory_path=tmp_path / "mem.jsonl",
        seed_defaults=False,
    )
    res = reg.propose(
        domain="tradfi",
        title="隐蔽未来函数测试",
        custom_code=sneaky_code,
        evaluate_now=True,
        use_subprocess_sandbox=True,
    )
    hyp = res["hypothesis"]
    assert hyp["status"] == STATUS_AUDIT_FAILED
    assert hyp["prefix_invariance_passed"] is False
    assert "PREFIX_INVARIANCE_LOOKAHEAD" in hyp["retirement_reason"]


def test_dsr_deflates_under_multiple_trials_and_three_domains_evolve_cleanly(tmp_path: Path) -> None:
    # 构造贴近真实市场波动（夏普约 0.8~1.8）的温和趋势序列，验证 DSR 随试验次数增加严格收敛
    rets = [(0.012 if (i % 7 in {0, 1, 2, 4}) else -0.011) for i in range(200)]
    bars = _make_bars_from_returns(rets)
    r_one = forge_and_audit_strategy(
        "美股趋势跟随",
        domain="tradfi",
        bars=bars,
        total_trials=1,
        use_subprocess_sandbox=False,
    )
    r_many = forge_and_audit_strategy(
        "美股趋势跟随",
        domain="tradfi",
        bars=bars,
        total_trials=500,
        use_subprocess_sandbox=False,
    )
    assert r_one["ok"] is True and r_many["ok"] is True
    assert r_one["benchmarks"] is not None
    assert "buy_and_hold" in r_one["benchmarks"]
    assert "ema_trend_20_60" in r_one["benchmarks"]
    assert "vol_target_mom" in r_one["benchmarks"]
    assert 0.0 < r_many["dsr_prob"] < r_one["dsr_prob"]

    # 三市场种子假设全自动演进（纯离线模式，不访问外部网络）
    reg = HypothesisRegistry(
        path=tmp_path / "hyp_all.json",
        memory_path=tmp_path / "mem_all.jsonl",
        seed_defaults=True,
    )
    ev = reg.evolve_domain("all", allow_network=False, use_subprocess_sandbox=True)
    assert ev["ok"] is True
    assert ev["evaluated"] == 6
    for dom in ("tradfi", "crypto", "prediction"):
        snap = reg.snapshot(domain=dom)
        assert snap["total"] == 2
        for item in snap["hypotheses"]:
            assert item["prefix_invariance_passed"] is True
            assert item["eval_count"] == 1


def test_hypothesis_lifecycle_promotion_then_auto_retirement_feeds_causal_memory(tmp_path: Path) -> None:
    # 严格因果策略：近 5 根上涨做多，近 5 根下跌空仓（仅用历史，零未来函数）
    causal_code = """
def generate_signals(bars):
    closes = []
    sigs = []
    for b in bars:
        c = float(b["close"])
        closes.append(c)
        if len(closes) < 8:
            sigs.append(0)
        elif closes[-1] > closes[-6]:
            sigs.append(1)
        else:
            sigs.append(-1)
    return sigs
"""
    mem_path = tmp_path / "critic_mem.jsonl"
    reg = HypothesisRegistry(
        path=tmp_path / "life.json",
        memory_path=mem_path,
        seed_defaults=False,
    )
    # 阶段 1：构造清晰分阶段波段行情（OOS 含明显上涨+下跌两个趋势波段，确保 >=2 笔交易且稳定跑赢 Buy&Hold）
    strong_trend_rets = ([-0.008] * 45) + ([0.010] * 55) + ([0.010] * 35) + ([-0.010] * 45)
    good_bars = _make_bars_from_returns(strong_trend_rets)

    p_res = reg.propose(
        domain="crypto",
        title="双边趋势孵化测试",
        custom_code=causal_code,
        evaluate_now=True,
        use_subprocess_sandbox=False,
        bars_override=good_bars,
    )
    hid = p_res["hypothesis"]["hypothesis_id"]
    assert p_res["hypothesis"]["prefix_invariance_passed"] is True

    # 第二轮同样强 OOS -> 自动晋升 PROMOTED
    reg.evolve_domain("crypto", use_subprocess_sandbox=False, bars_by_domain={"crypto": good_bars})
    snap_after_2 = reg.snapshot(domain="crypto")
    rec_2 = next(h for h in snap_after_2["hypotheses"] if h["hypothesis_id"] == hid)
    assert rec_2["status"] == STATUS_PROMOTED

    # 阶段 2：市场切换为高频来回打脸锯齿震荡（每 5 根立刻反向），策略连续两轮 OOS 亏损 -> 自动衰减退役并写入因果记忆
    whipsaw_rets = (([0.008] * 5) + ([-0.008] * 5)) * 18
    bad_bars = _make_bars_from_returns(whipsaw_rets)
    reg.evolve_domain("crypto", use_subprocess_sandbox=False, bars_by_domain={"crypto": bad_bars})
    reg.evolve_domain("crypto", use_subprocess_sandbox=False, bars_by_domain={"crypto": bad_bars})

    snap_retired = reg.snapshot(domain="crypto")
    rec_end = next(h for h in snap_retired["hypotheses"] if h["hypothesis_id"] == hid)
    assert rec_end["status"] == STATUS_DECAYED_RETIRED
    assert rec_end["critic_recorded"] is True

    # 严格因果校验：历史过去时间点（2020年）绝看不到 2026 年退役教训；当前时间点可见
    mem = EpisodicReflectionMemory(path=mem_path)
    past_hits = mem.query("趋势", domain="crypto", as_of_utc="2020-01-01T00:00:00+00:00", limit=5)
    assert len(past_hits) == 0
    now_hits = mem.query("趋势", domain="crypto", limit=5)
    assert len(now_hits) == 1
    assert "自动退役" in now_hits[0].lesson


def test_autopilot_job_13_http_routes_mcp_and_cli(tmp_path: Path, capsys) -> None:
    orch = AutopilotOrchestrator(
        runtime_config_path=tmp_path / "rt.json",
        hypothesis_registry_path=tmp_path / "hyp.json",
        memory_path=tmp_path / "mem.jsonl",
    )
    st = orch.get_status()
    assert st["job_count"] == 27
    j13 = orch.run_job_now("prism_mind_hypothesis_evolution")
    assert j13["ok"] is True

    srv = create_server(
        "127.0.0.1",
        0,
        runtime_config_path=tmp_path / "rt_srv.json",
        secrets_path=tmp_path / "sec_srv.json",
        enable_background_feeds=False,
    )
    from quant_system.dashboard.autopilot_orchestrator import get_autopilot_orchestrator
    srv_orch = get_autopilot_orchestrator(
        runtime_config_path=srv.runtime_config_path,
        secrets_path=srv.secrets_path,
        kill_switch_path=srv.kill_switch_path,
        auto_start=False,
    )
    srv_orch.hypothesis_registry_path = tmp_path / "srv_hyp.json"
    srv_orch.memory_path = tmp_path / "srv_mem.jsonl"
    port = srv.server_port
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        base = f"http://127.0.0.1:{port}"
        with urllib.request.urlopen(f"{base}/api/prism-mind/hypotheses?domain=tradfi", timeout=10) as resp:
            hyp_snap = json.loads(resp.read().decode("utf-8"))
        assert hyp_snap["ok"] is True
        assert hyp_snap["domain"] == "tradfi"

        req = urllib.request.Request(
            f"{base}/api/prism-mind/hypotheses/propose",
            data=json.dumps({"domain": "tradfi", "prompt": "美股趋势护盾"}).encode("utf-8"),
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Origin": base,
                "X-PrismQuant-Token": srv.csrf_token,
            },
        )
        with urllib.request.urlopen(req, timeout=20) as resp:
            prop = json.loads(resp.read().decode("utf-8"))
        assert prop["ok"] is True
        assert prop["hypothesis"]["prefix_invariance_passed"] is True
    finally:
        srv.shutdown()
        srv.server_close()

    mcp_res = dispatch_mcp_tool("prism_hypothesis_registry", {"domain": "all"})
    assert mcp_res["ok"] is True
    assert mcp_res["total"] >= 6

    rc = cli_main(["hypotheses", "--domain", "all", "--json"])
    assert rc == 0
    cli_out = json.loads(capsys.readouterr().out)
    assert cli_out["ok"] is True
    assert cli_out["total"] >= 6
