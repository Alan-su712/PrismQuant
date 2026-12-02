"""Route A（PrismPredict v4.0）多支柱真 Alpha 与四项底层止血修复专项回归测试。

覆盖范围：
1. 官方 Gamma 结算优先（不再将 Gamma outcomePrices=["0","1"] 错判成币安单点赢单）；
2. PrismMake 因果做市回测改用真实 CLOB 终盘收敛结算（消除虚假币安单点正收益幻觉）；
3. 完备集套利全腿核验（拦截 3/13 漏腿假套利，放行完整核验事件，并过滤 >14 天资金黑洞）；
4. Deribit 期权曲面定价（Breeden-Litzenberger 数字价差含微笑斜率、美式单触及反射原理、因果 VRP 校准、相关性去重入账）；
5. 慢速高流动性事件盘官方 LP 双边做市（排除 5m/体育滚球盘、严格 lag>=1 滞后被动撮合、零当帧自成交、LP 奖励透明分项核算）；
6. PrismMind 慢盘 0 幻觉高确信自动执行 + `/api/prediction/route-a/status` 接口端到端验证。
"""

from __future__ import annotations

import json
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from quant_system.dashboard.autopilot_orchestrator import AutopilotOrchestrator
from quant_system.dashboard.server import create_server
from quant_system.prediction.combinatorial_arb import fetch_raw_gamma_events, scan_complete_set_arbs
from quant_system.prediction.crypto_short_pricer import auto_settle_expired_crypto_bets
from quant_system.prediction.deribit_options_pricer import (
    build_deribit_surface_from_rows,
    execute_deribit_surface_paper_entries,
    parse_crypto_strike_question,
    price_crypto_strike_from_surface,
    scan_deribit_crypto_strike_opportunities,
)
from quant_system.prediction.logit_market_maker import run_causal_maker_backtest
from quant_system.prediction.polymarket_client import PolymarketClient
from quant_system.prediction.prediction_ledger import PredictionPaperLedger
from quant_system.prediction.slow_lp_maker import (
    compute_slow_lp_quote,
    is_slow_low_toxicity_market,
    step_slow_lp_paper_engine,
)
from quant_system.runtime_config import UserRuntimeConfig, save_runtime_config


def test_official_gamma_resolution_overrides_binance_spot_mismatch(tmp_path: Path) -> None:
    """官方 Gamma 明确裁决 DOWN 赢 (["0","1"]) 时，绝不能被币安单点假结算翻盘为赢。"""
    ledger_p = tmp_path / "ledger.json"
    lg = PredictionPaperLedger(ledger_path=ledger_p, initial_capital=1000.0)
    t_open = datetime(2026, 12, 2, 3, 6, 0, tzinfo=timezone.utc)
    lg.place_paper_bet(
        market_id="7493197",
        question="XRP 5m Up or Down",
        side="YES",
        entry_prob=0.70,
        calibrated_prob_side=0.80,
        stake_usd=40.0,
        extra_meta={
            "is_crypto_short": True,
            "event_start_utc": "2026-12-02T03:05:00+00:00",
            "end_date": "2026-12-02T03:10:00+00:00",
            "underlying_symbol": "XRPUSDT",
            "venue": "polymarket",
        },
        now=t_open,
    )

    def _gamma_transport(method: str, url: str, headers: dict, body: Any, timeout: float) -> Any:
        if "/markets/7493197" in url:
            return {
                "id": "7493197",
                "closed": True,
                "outcomePrices": '["0", "1"]',
                "resolutionSource": "https://data.chain.link/streams/xrp-usd-twap-60s-streams",
            }
        raise AssertionError(f"unexpected url: {url}")

    # 故意传一个会返回 UP 赢的币安 transport，验证官方 Gamma 裁决绝对优先！
    def _binance_up_transport(method: str, url: str, headers: dict, body: Any, timeout: float) -> Any:
        s_ms = int(datetime(2026, 12, 2, 3, 5, 0, tzinfo=timezone.utc).timestamp() * 1000)
        return [
            [s_ms, "1.000", "1.010", "0.999", "1.005", "100", s_ms + 59999],
            [s_ms + 240000, "1.005", "1.020", "1.001", "1.015", "100", s_ms + 299999],
        ]

    cli = PolymarketClient(transport=_gamma_transport, timeout=3.0)
    settled = auto_settle_expired_crypto_bets(
        lg,
        now=datetime(2026, 12, 2, 3, 10, 30, tzinfo=timezone.utc),
        transport=_binance_up_transport,
        client=cli,
    )
    assert len(settled) == 1
    assert settled[0]["outcome_up_won"] is False
    assert settled[0]["resolution_method"] == "POLYMARKET_GAMMA_OFFICIAL"
    assert lg.state["settled"][0]["outcome_won"] is False
    assert lg.state["settled"][0]["pnl_usd"] == -40.0


def test_prism_make_backtest_uses_true_clob_convergence_not_fake_binance_spot() -> None:
    """PrismMake 因果回测必须按真实 CLOB 收敛价结算，绝不因币安单点高于开盘而虚构盈利。"""
    # 构造市场：模型偏多买进 YES 后，真实 CLOB 崩盘至 0.02（官方 TWAP 判输），但最后一帧币安 spot 虚高于 open！
    frames: list[dict[str, Any]] = []
    for i in range(15):
        mb = 0.49 if i < 3 else 0.01
        ma = 0.51 if i < 3 else 0.03
        frames.append({
            "_ts_utc": f"2026-12-02T03:00:{i*2:02d}+00:00",
            "market_id": "m_toxic",
            "underlying_symbol": "ETHUSDT",
            "seconds_to_expiry": 240 - i * 16,
            "short_interval_sec": 300,
            "spot_price": 1700.0 if i < 14 else 1705.0,  # 币安单点高于开盘 1700
            "window_open_price": 1700.0,
            "calibrated_prob_yes": 0.80 if i < 3 else 0.45,
            "market_prob_yes": 0.5 * (mb + ma),
            "clob_best_bid_yes": mb,
            "clob_best_ask_yes": ma,
            "sigma_1m_pct": 0.15,
        })
    res = run_causal_maker_backtest(frames_by_market={"m_toxic": frames}, min_frames_per_market=10)
    assert res["settlement_source"] == "TRUE_CLOB_CONVERGENCE"
    assert res["total_fills"] >= 1
    # 买入 YES 后真实 CLOB 收敛到 0.00，必须如实记亏而非借币安 spot=1705 假结 $1.00！
    assert res["pure_spread_pnl_usd"] < 0.0


def test_combinatorial_arb_blocks_incomplete_partial_event_legs() -> None:
    """局部 /markets 聚合仅拿到 3/13 腿（加总 0.61）时，拉取 /events/{id} 补全或直接拦死假套利。"""
    # 1) 未通过完整核验的局部事件（complete_event_verified=False）必须被 scan_complete_set_arbs 拦截
    partial_ev = {
        "id": "1485683",
        "title": "TIME Person of the Year 2026",
        "negRisk": True,
        "complete_event_verified": False,
        "markets": [
            {"id": "a", "question": "A?", "groupItemTitle": "A", "outcomePrices": '["0.37","0.63"]', "clobTokenIds": '["ta","tan"]', "bestAsk": 0.37, "liquidityNum": 5000},
            {"id": "b", "question": "B?", "groupItemTitle": "B", "outcomePrices": '["0.17","0.83"]', "clobTokenIds": '["tb","tbn"]', "bestAsk": 0.17, "liquidityNum": 5000},
            {"id": "c", "question": "C?", "groupItemTitle": "C", "outcomePrices": '["0.07","0.93"]', "clobTokenIds": '["tc","tcn"]', "bestAsk": 0.07, "liquidityNum": 5000},
        ],
    }
    assert scan_complete_set_arbs([partial_ev]) == []

    # 2) 即使 complete_event_verified=True，若 gamma_mid 之和 < 0.88（明显缺腿），仍必须拦截
    suspicious_ev = {**partial_ev, "complete_event_verified": True}
    assert scan_complete_set_arbs([suspicious_ev]) == []

    # 3) fetch_raw_gamma_events 对数字 event_id 主动调 /events/{id} 补全全部子盘并标记 complete_event_verified=True
    def _mock_gamma(method: str, url: str, headers: dict, body: Any, timeout: float) -> Any:
        if "/events/1485683" in url:
            return {
                "id": "1485683",
                "title": "TIME Person of the Year 2026",
                "negRisk": True,
                "markets": [
                    {"id": f"m{i}", "question": f"Cand {i}", "outcomePrices": '["0.20","0.80"]', "clobTokenIds": f'["ty{i}","tn{i}"]', "liquidityNum": 5000}
                    for i in range(5)
                ],
            }
        return [
            {"id": "m0", "question": "Cand 0", "outcomePrices": '["0.20","0.80"]', "clobTokenIds": '["ty0","tn0"]', "negRisk": True, "events": [{"id": "1485683", "negRisk": True}]},
            {"id": "m1", "question": "Cand 1", "outcomePrices": '["0.20","0.80"]', "clobTokenIds": '["ty1","tn1"]', "negRisk": True, "events": [{"id": "1485683", "negRisk": True}]},
        ]

    evs = fetch_raw_gamma_events(PolymarketClient(transport=_mock_gamma, timeout=3.0), max_events=5)
    assert len(evs) == 1
    assert evs[0]["complete_event_verified"] is True
    assert len(evs[0]["markets"]) == 5


def test_deribit_options_pricer_smile_reflection_vrp_and_execution(tmp_path: Path) -> None:
    """Deribit 期权曲面须支持 Breeden-Litzenberger 单调性、单触及反射原理、因果 VRP 校准与相关性去重入账。"""
    now = datetime(2026, 12, 2, 4, 0, 0, tzinfo=timezone.utc)
    # 构造含典型看跌微笑斜率的 BTC 期权链（spot = 60,000）
    rows = []
    for k, iv in [(50000, 72.0), (55000, 62.0), (58000, 56.0), (60000, 52.0), (65000, 50.0), (70000, 54.0)]:
        rows.append({"instrument_name": f"BTC-11DEC26-{k}-C", "mark_iv": iv, "underlying_price": 60000.0})
        rows.append({"instrument_name": f"BTC-25DEC26-{k}-C", "mark_iv": iv + 2.0, "underlying_price": 60200.0})
    surf = build_deribit_surface_from_rows("BTC", rows, now=now)
    assert surf["spot_price"] == 60000.0

    # 欧式门槛单调性：P(S > 55k) > P(S > 60k) > P(S > 65k)
    p55 = price_crypto_strike_from_surface(surface=surf, strike_usd=55000.0, payoff_type="EURO_ABOVE", target_t_yr=10 / 365.0, vrp_ratio=0.90)
    p60 = price_crypto_strike_from_surface(surface=surf, strike_usd=60000.0, payoff_type="EURO_ABOVE", target_t_yr=10 / 365.0, vrp_ratio=0.90)
    p65 = price_crypto_strike_from_surface(surface=surf, strike_usd=65000.0, payoff_type="EURO_ABOVE", target_t_yr=10 / 365.0, vrp_ratio=0.90)
    assert p55 and p60 and p65
    assert p55["prob_yes"] > p60["prob_yes"] > p65["prob_yes"]
    assert p60["pricing_method"] == "BREEDEN_LITZENBERGER_SMILE"

    # 美式单触及概率必须严格大于同期同价欧式到期概率
    p_touch_up = price_crypto_strike_from_surface(surface=surf, strike_usd=65000.0, payoff_type="TOUCH_UP", target_t_yr=10 / 365.0, vrp_ratio=0.90)
    assert p_touch_up and p_touch_up["prob_yes"] > p65["prob_yes"]
    assert p_touch_up["pricing_method"] == "GBM_REFLECTION_ONE_TOUCH"

    # 严禁匹配 5m Up/Down 市场
    assert parse_crypto_strike_question("Bitcoin Up or Down - Dec 2 10:00AM-10:05AM", "2026-12-02T15:05:00Z") is None
    sem = parse_crypto_strike_question("Will the price of Bitcoin be above $58,000 on December 11?", "2026-12-11T08:00:00Z")
    assert sem is not None and sem["asset"] == "BTC" and sem["payoff_type"] == "EURO_ABOVE" and sem["strike_usd"] == 58000.0

    # 扫描并自动写入模拟盘（相关性去重：同币同方向只建 1 笔）
    mkts = [
        {
            "id": "pm_btc_58k",
            "question": "Will the price of Bitcoin be above $58,000 on December 11?",
            "endDate": "2026-12-11T08:00:00Z",
            "outcomePrices": '["0.50", "0.50"]',
            "clobTokenIds": '["tok_58_y", "tok_58_n"]',
            "liquidityNum": 50000.0,
            "feesEnabled": False,
        },
        {
            "id": "pm_btc_55k",
            "question": "Will the price of Bitcoin be above $55,000 on December 11?",
            "endDate": "2026-12-11T08:00:00Z",
            "outcomePrices": '["0.65", "0.35"]',
            "clobTokenIds": '["tok_55_y", "tok_55_n"]',
            "liquidityNum": 50000.0,
            "feesEnabled": False,
        },
    ]
    books = {
        "tok_58_y": {"best_bid": 0.49, "best_ask": 0.50, "asks": [{"price": 0.50, "size": 500.0}], "bids": [{"price": 0.49, "size": 500.0}]},
        "tok_58_n": {"best_bid": 0.50, "best_ask": 0.51, "asks": [{"price": 0.51, "size": 500.0}], "bids": [{"price": 0.50, "size": 500.0}]},
        "tok_55_y": {"best_bid": 0.64, "best_ask": 0.65, "asks": [{"price": 0.65, "size": 500.0}], "bids": [{"price": 0.64, "size": 500.0}]},
        "tok_55_n": {"best_bid": 0.35, "best_ask": 0.36, "asks": [{"price": 0.36, "size": 500.0}], "bids": [{"price": 0.35, "size": 500.0}]},
    }
    scan = scan_deribit_crypto_strike_opportunities(
        surfaces_override={"BTC": surf},
        raw_markets_override=mkts,
        clob_books_override=books,
        kline_transport=lambda *a, **kw: [],
        persist=False,
        now=now,
    )
    assert scan["ok"] is True
    assert scan["actionable_count"] >= 2

    lg = PredictionPaperLedger(ledger_path=tmp_path / "deribit_ledger.json", initial_capital=1000.0)
    placed = execute_deribit_surface_paper_entries(scan, lg, now=now)
    # 两个都是 BTC YES 方向，相关性聚类护栏必须只开 1 笔最强的！
    assert len(placed) == 1
    assert lg.state["positions"][0]["strategy_pillar"] == "DERIBIT_SURFACE"


def test_slow_lp_maker_filters_toxic_markets_and_enforces_causal_lag1_fills(tmp_path: Path) -> None:
    """慢盘 LP 做市须过滤 5m/体育滚球盘、严格滞后 lag>=1 撮合（绝不当帧自成交）并分项核算 LP 奖励。"""
    now = datetime(2026, 12, 2, 4, 0, 0, tzinfo=timezone.utc)
    raw_mkts = [
        {
            "id": "m_sports",
            "question": "Knicks vs. Bulls",
            "endDate": "2026-12-10T00:00:00Z",
            "outcomePrices": '["0.55","0.45"]',
            "liquidityNum": 500_000.0,
            "rewardsMaxSpread": 3.5,
            "rewardsMinSize": 50,
            "clobRewards": [{"rewardsDailyRate": 500}],
            "clobTokenIds": '["ts_y","ts_n"]',
        },
        {
            "id": "m_fed",
            "question": "Will the Fed hold interest rates in December?",
            "endDate": "2026-12-15T23:59:00Z",
            "outcomePrices": '["0.50","0.50"]',
            "liquidityNum": 200_000.0,
            "rewardsMaxSpread": 3.5,
            "rewardsMinSize": 50,
            "clobRewards": [{"rewardsDailyRate": 400}],
            "clobTokenIds": '["tf_y","tf_n"]',
            "bestBid": 0.49,
            "bestAsk": 0.51,
        },
    ]
    assert is_slow_low_toxicity_market(raw_mkts[0], now=now)[0] is False
    assert is_slow_low_toxicity_market(raw_mkts[1], now=now)[0] is True

    q = compute_slow_lp_quote(market_bid=0.49, market_ask=0.51, rewards_max_spread_cents=3.5)
    assert q["bid_active"] and q["ask_active"]
    assert q["bid_price"] < 0.51 and q["ask_price"] > 0.49
    assert q["lp_score_norm"] > 0.0

    sp = tmp_path / "slow_lp.json"
    # 第 1 轮挂单：严禁当帧自成交 (fills == 0)
    r1 = step_slow_lp_paper_engine(
        raw_markets_override=raw_mkts,
        clob_books_override={"tf_y": {"best_bid": 0.49, "best_ask": 0.51}},
        state_path=sp,
        now=now,
    )
    assert r1["fills_this_cycle"] == 0
    assert r1["active_markets_count"] == 1
    posted_bid = r1["active_quotes"][0]["bid_price"]

    # 第 2 轮（60s 后）：盘口卖一向下穿透上轮挂单买价 -> 触发 1 笔被动买单成交 + 累计官方 LP 奖励
    r2 = step_slow_lp_paper_engine(
        raw_markets_override=raw_mkts,
        clob_books_override={"tf_y": {"best_bid": round(posted_bid - 0.01, 4), "best_ask": posted_bid}},
        state_path=sp,
        now=now + timedelta(seconds=60),
    )
    assert r2["fills_this_cycle"] == 1
    assert r2["total_fills"] == 1
    assert r2["lp_rewards_accrued_usd"] > 0.0


def test_prism_mind_auto_execution_and_route_a_http_endpoint(tmp_path: Path) -> None:
    """PrismMind 0 幻觉高确信裁决须真实入账模拟盘，且 /api/prediction/route-a/status 返回四支柱汇总。"""
    cfg_p = tmp_path / "user_config.json"
    save_runtime_config(
        UserRuntimeConfig(
            prediction_auto_enabled=True,
            prediction_alpha_mode="route_a_multi_alpha",
            prediction_paper_capital_usd=1000.0,
        ),
        cfg_p,
    )
    scan_p = tmp_path / "pred_scan.json"
    ledger_p = tmp_path / "pred_ledger.json"
    scan_p.write_text(
        json.dumps(
            {
                "rows": [
                    {
                        "market_id": "macro_cpi_1",
                        "question_zh": "美国 12 月核心 CPI 同比低于 2.8%？",
                        "is_crypto_short": False,
                        "market_prob_yes": 0.42,
                        "calibrated_prob_yes": 0.68,
                        "best_ask_yes": 0.43,
                        "best_bid_yes": 0.41,
                        "net_edge_pct": 18.0,
                        "end_date": "2026-12-20T15:00:00+00:00",
                        "book_source": "CLOB_L2",
                    }
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    orch = AutopilotOrchestrator(
        runtime_config_path=cfg_p,
        pred_scan_path=scan_p,
        pred_ledger_path=ledger_p,
        pred_deribit_path=tmp_path / "deribit.json",
        pred_slow_lp_path=tmp_path / "slow_lp.json",
        memory_path=tmp_path / "mem.jsonl",
        kill_switch_path=tmp_path / "kill.flag",
    )
    res = orch._job_prism_mind_auto_debate()
    assert res["ok"] is True
    assert len(res["payload"]["auto_executed"]) == 1
    lg_doc = json.loads(ledger_p.read_text(encoding="utf-8"))
    assert len(lg_doc["positions"]) == 1
    assert lg_doc["positions"][0]["strategy_pillar"] == "PRISM_MIND_AUTO"

    # 验证 /api/prediction/route-a/status 路由可用
    srv = create_server(
        "127.0.0.1",
        0,
        runtime_config_path=cfg_p,
        secrets_path=tmp_path / "secrets.json",
        enable_background_feeds=False,
    )
    try:
        import threading

        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        with urllib.request.urlopen(f"http://127.0.0.1:{srv.server_port}/api/prediction/route-a/status", timeout=5) as r:
            body = json.loads(r.read().decode("utf-8"))
            assert body["ok"] is True
            assert body["alpha_mode"] == "route_a_multi_alpha"
            assert "pillar_positions" in body
    finally:
        srv.shutdown()
        srv.server_close()
