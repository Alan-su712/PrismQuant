"""Autopilot 后台云端 LLM 四重防烧 Token 护栏专项回归测试。"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

from quant_system.dashboard.autopilot_orchestrator import AutopilotOrchestrator


class _FakeVerdict:
    def __init__(self, *, engine_mode: str) -> None:
        self._d = {
            "action": "HOLD",
            "engine_mode": engine_mode,
            "hallucination_rate": 0.0,
            "consensus_score": 0.7,
            "net_edge_pct": 1.0,
            "final_prob_yes": 0.5,
        }

    def to_dict(self) -> dict:
        return dict(self._d)


def test_prism_mind_auto_debate_caches_market_for_4h_and_caps_daily_quota(tmp_path: Path) -> None:
    """同一慢速事件在 4h 内且赔率变化 <5% 不得重复调云端 LLM；超单日上限自动切回 $0 本地。"""
    scan_p = tmp_path / "scan.json"
    scan_p.write_text(
        json.dumps(
            {
                "rows": [
                    {
                        "market_id": "slow_evt_1",
                        "question": "Will Fed cut rates in June?",
                        "market_prob_yes": 0.52,
                        "calibrated_prob_yes": 0.55,
                        "net_edge_pct": 3.0,
                        "liquidity_usd": 100000.0,
                        "is_crypto_short": False,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    orch = AutopilotOrchestrator(
        runtime_config_path=tmp_path / "rt.json",
        pred_scan_path=scan_p,
        pred_ledger_path=tmp_path / "ledger.json",
        memory_path=tmp_path / "mem.jsonl",
        hypothesis_registry_path=tmp_path / "hyp.json",
    )
    orch.set_mind_auto_llm(True)
    orch._llm_max_auto_calls_per_day = 2

    calls: list[bool] = []

    def fake_debate(self, **kwargs):
        calls.append(bool(kwargs.get("use_llm")))
        return _FakeVerdict(engine_mode="LLM_VERIFIED" if kwargs.get("use_llm") else "DETERMINISTIC_LOCAL")

    with patch("quant_system.prism_mind.agents.PrismMindOrchestrator.run_debate", fake_debate):
        # 第 1 次：消耗 1 次云端配额并写入 4h 缓存
        orch._job_prism_mind_auto_debate()
        # 第 2 次（90 秒后，同一市场赔率未变）：必须命中缓存，0 次新调用
        orch._job_prism_mind_auto_debate()
        assert calls == [True]

        # 修改该市场赔率跳变 +8%（>=5%）：应重新触发 1 次云端 LLM（用掉第 2/2 次日配额）
        doc = json.loads(scan_p.read_text(encoding="utf-8"))
        doc["rows"][0]["market_prob_yes"] = 0.60
        scan_p.write_text(json.dumps(doc), encoding="utf-8")
        orch._job_prism_mind_auto_debate()
        assert calls == [True, True]

        # 再次赔率跳变 +8%：当日自动配额已满（2/2），必须自动降级 $0 本地引擎（use_llm=False）
        doc["rows"][0]["market_prob_yes"] = 0.69
        scan_p.write_text(json.dumps(doc), encoding="utf-8")
        orch._job_prism_mind_auto_debate()
        assert calls == [True, True, False]


def test_consecutive_llm_failures_trip_circuit_breaker(tmp_path: Path) -> None:
    """云端 LLM 连续失败 3 次时进入临时退避冷却（拒绝烧钱轰炸），但绝不篡改用户保存的开关与重启持久化。"""
    orch = AutopilotOrchestrator(
        runtime_config_path=tmp_path / "rt.json",
        pred_scan_path=tmp_path / "scan.json",
        pred_ledger_path=tmp_path / "ledger.json",
        memory_path=tmp_path / "mem.jsonl",
        hypothesis_registry_path=tmp_path / "hyp.json",
    )
    orch.set_mind_auto_llm(True)
    orch.set_mind_debate_llm(True)

    assert orch._record_auto_llm_outcome(succeeded=False) is False
    assert orch._record_auto_llm_outcome(succeeded=False) is False
    assert orch._record_auto_llm_outcome(succeeded=False) is True

    # 冷却期内拒绝继续消耗云端配额，但用户开关与落盘偏好必须保持 True
    assert orch._consume_auto_llm_quota(count=1) is False
    st = orch.get_status()
    assert st["llm_circuit_open"] is True
    assert st["llm_cooldown_remaining_sec"] > 0
    assert st["mind_auto_llm"] is True
    assert st["mind_debate_use_llm"] is True
    saved = json.loads(orch.prefs_path.read_text(encoding="utf-8"))
    assert saved["mind_auto_llm"] is True
    assert saved["mind_debate_use_llm"] is True

    # 模拟看板重启（重新实例化 Orchestrator）：持久化开关必须原样保留为 True，且冷却态清零
    orch_restarted = AutopilotOrchestrator(
        runtime_config_path=tmp_path / "rt.json",
        pred_scan_path=tmp_path / "scan.json",
        pred_ledger_path=tmp_path / "ledger.json",
        memory_path=tmp_path / "mem.jsonl",
        hypothesis_registry_path=tmp_path / "hyp.json",
    )
    assert orch_restarted.get_status()["mind_auto_llm"] is True
    assert orch_restarted.get_status()["mind_debate_use_llm"] is True
    assert orch_restarted._consume_auto_llm_quota(count=1) is True

    # 用户手动重新打开可立刻解除临时冷却
    orch.set_mind_auto_llm(True)
    assert orch.get_status()["llm_circuit_open"] is False
    assert orch._consume_auto_llm_quota(count=1) is True
