"""PrismMake × PrismMind 双核心旗舰架构对抗性回归测试（零未来函数 + 防 AI 幻觉 + 安全沙盒 + MCP 协议）。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from quant_system.prediction.dual_ws_feed import ClobTokenBookState, parse_polymarket_ws_message
from quant_system.prediction.logit_market_maker import (
    compute_logit_as_quotes,
    detect_cross_duration_arbitrage,
    polymarket_dynamic_taker_fee,
    run_causal_maker_backtest,
)
from quant_system.prism_mind.agents import PrismMindOrchestrator
from quant_system.prism_mind.mcp_bridge import handle_mcp_request
from quant_system.prism_mind.memory import EpisodicReflectionMemory
from quant_system.prism_mind.strategy_forge import audit_strategy_ast, forge_and_audit_strategy


def test_polymarket_ws_parser_handles_book_delta_and_tick_size() -> None:
    """验证 Polymarket CLOB Market WS 协议全消息类型解析（含 size=='0' 清档与 tick_size_change）。"""
    books: dict[str, ClobTokenBookState] = {}
    n1 = parse_polymarket_ws_message(
        {
            "event_type": "book",
            "asset_id": "tok-yes-1",
            "bids": [{"price": "0.48", "size": "120"}, {"price": "0.47", "size": "200"}],
            "asks": [{"price": "0.52", "size": "80"}, {"price": "0.54", "size": "150"}],
        },
        books,
        now_ms=1000.0,
    )
    assert n1 == 1
    assert books["tok-yes-1"].best_bid == 0.48
    assert books["tok-yes-1"].best_ask == 0.52

    # 撤掉 0.48 买一档位 -> 买一自动回落至 0.47
    parse_polymarket_ws_message(
        {
            "event_type": "price_change",
            "price_changes": [{"asset_id": "tok-yes-1", "price": "0.48", "size": "0", "side": "BUY"}],
        },
        books,
        now_ms=1100.0,
    )
    assert books["tok-yes-1"].best_bid == 0.47

    # 动态 tick_size 切换与成交费率更新
    parse_polymarket_ws_message(
        [
            {"event_type": "tick_size_change", "asset_id": "tok-yes-1", "new_tick_size": "0.001"},
            {"event_type": "last_trade_price", "asset_id": "tok-yes-1", "price": "0.97", "fee_rate_bps": "150"},
        ],
        books,
        now_ms=1200.0,
    )
    assert books["tok-yes-1"].tick_size == 0.001
    assert books["tok-yes-1"].fee_rate_bps == 150.0


def test_logit_as_quotes_bounds_inventory_skew_and_toxic_cancel() -> None:
    """验证 Logit A-S 严格 Post-Only 不越界、库存偏斜单调下压保留价、现货脉冲触发毒流撤单。"""
    q_flat = compute_logit_as_quotes(
        fair_prob=0.55,
        market_bid=0.52,
        market_ask=0.54,
        seconds_remaining=180.0,
        inventory_shares=0.0,
    )
    q_long = compute_logit_as_quotes(
        fair_prob=0.55,
        market_bid=0.52,
        market_ask=0.54,
        seconds_remaining=180.0,
        inventory_shares=25.0,
    )
    assert q_flat.bid_price is not None and q_flat.ask_price is not None
    assert 0.01 <= q_flat.bid_price < 0.54  # Post-Only: 买单严格低于市场卖一
    assert 0.52 < q_flat.ask_price <= 0.99  # Post-Only: 卖单严格高于市场买一
    assert q_long.reservation_prob < q_flat.reservation_prob  # 多仓库存必须下调保留价促成去库存

    # 现货 250ms 急拉 +16bps -> 撤销空仓卖单防被扫穿
    q_toxic = compute_logit_as_quotes(
        fair_prob=0.55,
        market_bid=0.52,
        market_ask=0.54,
        seconds_remaining=180.0,
        inventory_shares=0.0,
        spot_pulse_bps=16.0,
    )
    assert q_toxic.ask_active is False
    assert "TOXIC_UP_PULSE_CANCEL_ASK" in q_toxic.toxic_guard_reason


def test_cross_duration_5m_15m_dominance_arb_with_dynamic_fee() -> None:
    """验证 5m vs 15m 同到期单调支配套利精准扣除 Polymarket 动态费率。"""
    assert abs(polymarket_dynamic_taker_fee(0.50, fee_rate=0.0625) - 0.015625) < 1e-6
    assert polymarket_dynamic_taker_fee(0.95) < polymarket_dynamic_taker_fee(0.50)

    rows = [
        {
            "market_id": "m-5m",
            "is_crypto_short": True,
            "underlying_symbol": "BTCUSDT",
            "short_interval_sec": 300,
            "end_date": "2026-12-01T18:15:00+00:00",
            "window_open_price": 60_000.0,  # S0_5m <= S0_15m => 5m UP + 15m DOWN 必兑付 >= $1
            "clob_best_ask_yes": 0.44,
            "clob_best_ask_no": 0.58,
            "clob_depth_ok": True,
        },
        {
            "market_id": "m-15m",
            "is_crypto_short": True,
            "underlying_symbol": "BTCUSDT",
            "short_interval_sec": 900,
            "end_date": "2026-12-01T18:15:00+00:00",
            "window_open_price": 60_120.0,
            "clob_best_ask_yes": 0.55,
            "clob_best_ask_no": 0.45,
            "clob_depth_ok": True,
        },
    ]
    arbs = detect_cross_duration_arbitrage(rows, min_net_roi_pct=1.0)
    assert len(arbs) >= 1
    assert arbs[0]["arb_kind"] == "CROSS_DURATION_DOMINANCE_5M_15M"
    assert arbs[0]["net_roi_pct"] > 5.0


def test_causal_maker_backtest_never_fills_on_same_frame() -> None:
    """对抗性零未来函数测试：单帧骤降行情下绝不可当帧自成交，必须滞后 >= 1 帧才撮合。"""
    frames = []
    for i in range(25):
        # 始终处于平稳 48c/52c 盘口，绝不触及宽安全垫挂单 -> 严格应为 0 成交
        frames.append({
            "_ts_utc": f"2026-12-01T18:00:{i:02d}+00:00",
            "market_id": "m-flat",
            "underlying_symbol": "BTCUSDT",
            "seconds_to_expiry": 240 - i,
            "short_interval_sec": 300,
            "spot_price": 60_000.0,
            "window_open_price": 60_000.0,
            "calibrated_prob_yes": 0.50,
            "market_prob_yes": 0.50,
            "clob_best_bid_yes": 0.48,
            "clob_best_ask_yes": 0.52,
            "sigma_1m_pct": 0.15,
        })
    res = run_causal_maker_backtest(frames_by_market={"m-flat": frames}, min_frames_per_market=10)
    assert res["zero_lookahead_verified"] is True
    assert res["total_fills"] == 0


def test_prism_mind_anti_hallucination_aborts_fabricated_evidence(tmp_path: Path) -> None:
    """对抗性防 AI 幻觉测试：若 LLM 捏造不存在的证据 ID (E99)，必须触发 ABSTAIN_HALLUCINATION 硬熔断。"""

    class _HallucinatingMockLLM:
        api_key = "mock-key"

        def complete_json(self, system: str, prompt: str, *, max_tokens: int | None = None) -> dict[str, Any]:
            return {
                "stance": "BULL",
                "prob_yes": 0.88,
                "confidence": 0.95,
                "thesis": "根据内部绝密消息 E99 必涨无疑。",
                "claims": [
                    {"text": "捏造指标显示 99% 胜率", "evidence_ids": ["E99"]},
                    {"text": "另一条毫无证据支撑的幻想", "evidence_ids": []},
                ],
                "risk_flags": [],
            }

    orch = PrismMindOrchestrator(memory_path=tmp_path / "mem.jsonl", llm_client=_HallucinatingMockLLM())
    verdict = orch.run_debate(
        subject="Will BTC hit 200k tomorrow?",
        market_prob=0.50,
        quant_prior_prob=0.52,
        use_llm=True,
    )
    assert verdict.action == "ABSTAIN_HALLUCINATION"
    assert verdict.hallucination_rate > 0.35
    assert "E99" in verdict.grounding_audits["Quantist"]["fabricated_ids"]
    assert verdict.suggested_kelly_frac == 0.0


def test_causal_episodic_memory_blocks_future_settlements(tmp_path: Path) -> None:
    """对抗性防时间穿越测试：查询 as_of_utc=12-01 时，12-10 才结算的未来记忆必须 100% 被物理屏蔽。"""
    mem = EpisodicReflectionMemory(path=tmp_path / "mem.jsonl")
    mem.record_outcome(
        record_id="past-1",
        subject="Fed rate decision November",
        domain="prediction",
        decided_utc="2026-11-01T10:00:00+00:00",
        available_utc="2026-11-10T18:00:00+00:00",
        predicted_prob=0.72,
        market_prob=0.60,
        outcome_yes=True,
    )
    mem.record_outcome(
        record_id="future-1",
        subject="Fed rate decision December",
        domain="prediction",
        decided_utc="2026-12-01T10:00:00+00:00",
        available_utc="2026-12-10T18:00:00+00:00",
        predicted_prob=0.80,
        market_prob=0.55,
        outcome_yes=False,
    )
    hits = mem.query("Fed rate decision", domain="prediction", as_of_utc="2026-12-01T12:00:00+00:00")
    ids = [h.record_id for h in hits]
    assert "past-1" in ids
    assert "future-1" not in ids


def test_strategy_forge_blocks_malicious_ast_and_hidden_lookahead() -> None:
    """对抗性策略工坊测试：拦截恶意系统调用、静态 shift(-1)，并由 Prefix Invariance 物理捕获隐蔽未来函数。"""
    # 1) 恶意代码注入 -> AST 安全沙盒拦截
    bad_sec = audit_strategy_ast("import os\ndef generate_signals(bars):\n    os.system('echo pwn')\n    return [0]*len(bars)")
    assert bad_sec["ok"] is False and len(bad_sec["security_violations"]) >= 1

    # 2) 经典 shift(-1) 未来函数 -> AST 前瞻扫描拦截
    bad_shift = audit_strategy_ast("def generate_signals(bars):\n    x = bars.shift(-1)\n    return [0]*len(bars)")
    assert bad_shift["ok"] is False and len(bad_shift["lookahead_violations"]) >= 1

    # 3) 绕过静态 AST 命名检查的隐蔽未来函数（偷看最后一根 K 线收盘价 bars[-1]）-> Prefix Invariance 物理捕获！
    sneaky_lookahead = '''
def generate_signals(bars):
    final_px = bars[-1]["close"]
    return [1 if b["close"] < final_px else -1 for b in bars]
'''
    res_sneaky = forge_and_audit_strategy("sneaky", custom_code=sneaky_lookahead)
    assert res_sneaky["ok"] is False
    assert res_sneaky["stage_failed"] == "PREFIX_INVARIANCE_LOOKAHEAD"
    assert res_sneaky["overfit_verdict"] == "REJECTED_LOOKAHEAD_BIAS"

    # 4) 合法严格因果策略 -> 全部通过 AST + Prefix Invariance + Purged Walk-Forward
    res_good = forge_and_audit_strategy("双均线动量突破 + 低波动率过滤")
    assert res_good["ok"] is True
    assert res_good["prefix_invariance"]["passed"] is True
    assert "in_sample_60pct" in res_good["walk_forward"]
    assert "out_of_sample_40pct" in res_good["walk_forward"]


def test_mcp_jsonrpc_protocol_initialize_list_and_call() -> None:
    """验证标准 MCP JSON-RPC 2.0 协议初始化、工具枚举与安全调用。"""
    r_init = handle_mcp_request({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    assert r_init is not None and r_init["result"]["serverInfo"]["name"] == "prismquant-mcp"

    r_list = handle_mcp_request({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
    tool_names = [t["name"] for t in r_list["result"]["tools"]]
    assert "run_prism_mind_debate" in tool_names
    assert "forge_and_audit_strategy" in tool_names
    assert "run_prism_make_backtest" in tool_names

    r_call = handle_mcp_request({
        "jsonrpc": "2.0",
        "id": 3,
        "method": "tools/call",
        "params": {
            "name": "run_prism_mind_debate",
            "arguments": {"subject": "ETH breaks 5000", "market_prob": 0.45, "quant_prior_prob": 0.62},
        },
    })
    assert r_call is not None and r_call["result"]["isError"] is False
    parsed = json.loads(r_call["result"]["content"][0]["text"])
    assert parsed["hallucination_rate"] == 0.0
    assert parsed["action"] in {"BET_YES", "PASS"}
