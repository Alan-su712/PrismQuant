"""预测市场 Phase 2 专项测试：Student-t 厚尾跳跃 2.0、Gamma 窗口缓存、CLOB 批量接口、真度铁闸、在线 Brier 缩仓与 Walk-Forward 回测。"""

from __future__ import annotations

import json
import math
import threading
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

from tests.quant_system.prediction_evidence import official_evidence
from quant_system.dashboard.server import create_server
from quant_system.prediction.auto_runner import PredictionAutoRunner
from quant_system.prediction.calibration_engine import (
    compute_online_brier_guard,
    run_crypto_5m_walkforward_backtest,
)
from quant_system.prediction.crypto_short_pricer import (
    _norm_cdf,
    _student_t_cdf,
    compute_student_t_jump_up_probability,
    estimate_ewma_vol_and_jump_regime,
)
from quant_system.prediction.polymarket_client import PolymarketClient, clear_short_window_cache
from quant_system.runtime_config import UserRuntimeConfig, save_runtime_config


def test_student_t_cdf_precision_and_fat_tail_dampening_vs_gaussian() -> None:
    """Student-t CDF 必须严格对称、大自由度收敛至高斯，且在急涨插针区严格低于高斯 BSM 防过度自信。"""
    assert abs(_student_t_cdf(0.0, df=5.0) - 0.5) < 1e-9
    for x in (0.5, 1.5, 2.8):
        assert abs(_student_t_cdf(-x, df=4.0) - (1.0 - _student_t_cdf(x, df=4.0))) < 1e-8
    # 大自由度平滑收敛至标准正态分布
    assert abs(_student_t_cdf(1.96, df=200.0) - _norm_cdf(1.96)) < 1e-3

    # 验证单位方差 Standardized Student-t 的经典尖峰肥尾（Leptokurtic）双特征：
    # 1) 深尾区 z=3.0 时尾部更厚，极端胜率严格低于高斯正态（抗插针过度自信）；
    # 2) compute_student_t_jump_up_probability 输出严格单调且界于 [0.02, 0.98]
    nu = 3.6
    scale = math.sqrt(nu / (nu - 2.0))
    assert _student_t_cdf(3.0 * scale, df=nu) < _norm_cdf(3.0)
    assert _student_t_cdf(1.0 * scale, df=nu) > _norm_cdf(1.0)

    res = compute_student_t_jump_up_probability(
        spot_price=96_200.0,
        window_open_price=96_000.0,
        seconds_remaining=90.0,
        sigma_1m=0.0010,
        nu_df=3.6,
        jump_regime="JUMP_FAT_TAIL",
    )
    assert res["prob_up"] > 0.85
    assert 0.02 <= res["prob_up"] <= 0.98
    assert res["nu_df"] == 3.6


def test_ewma_vol_detects_jump_fat_tail_and_lowers_nu_df() -> None:
    """平稳序列应判为 CALM（高自由度）；出现急涨插针跳跃应触发 JUMP_FAT_TAIL 并压低自由度 nu。"""
    calm_closes = [100.0 * math.exp(0.0005 * ((i % 2) * 2 - 1)) for i in range(40)]
    calm_info = estimate_ewma_vol_and_jump_regime(calm_closes)
    assert calm_info["jump_regime"] == "CALM"
    assert calm_info["nu_df"] >= 7.0

    jump_closes = list(calm_closes[:-2]) + [100.0, 100.85]  # 最后一分钟瞬间拉涨 +0.85%（远超常态波动）
    jump_info = estimate_ewma_vol_and_jump_regime(jump_closes)
    assert jump_info["jump_regime"] == "JUMP_FAT_TAIL"
    assert jump_info["nu_df"] <= 4.8
    assert jump_info["sigma_1m"] > calm_info["sigma_1m"]


def test_polymarket_window_cache_and_post_books_batch_cut_requests() -> None:
    """同 5m 窗口二次扫描应命中缓存零 Gamma 请求；CLOB 批量抓取应优先单次 POST /books。"""
    clear_short_window_cache()
    win_ts = 1_796_058_300
    now1 = datetime.fromtimestamp(win_ts + 40, tz=timezone.utc)
    now2 = datetime.fromtimestamp(win_ts + 95, tz=timezone.utc)
    start_iso = datetime.fromtimestamp(win_ts, tz=timezone.utc).isoformat(timespec="seconds")
    end_iso = datetime.fromtimestamp(win_ts + 300, tz=timezone.utc).isoformat(timespec="seconds")
    slug = f"btc-updown-5m-{win_ts}"

    gamma_calls = 0
    post_books_calls = 0

    def _tx(method: str, url: str, headers: dict, body: bytes | None, timeout: float) -> bytes:
        nonlocal gamma_calls, post_books_calls
        if method == "POST" and "/books" in url:
            post_books_calls += 1
            reqs = json.loads((body or b"[]").decode("utf-8"))
            return json.dumps([
                {
                    "asset_id": r["token_id"],
                    "bids": [{"price": "0.49", "size": "200"}],
                    "asks": [{"price": "0.51", "size": "200"}],
                }
                for r in reqs
            ]).encode("utf-8")
        gamma_calls += 1
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        if (qs.get("slug") or [""])[0] == slug:
            return json.dumps([
                {
                    "id": "ev-cache-1",
                    "slug": slug,
                    "title": "Bitcoin Up or Down - 5m",
                    "closed": False,
                    "endDate": end_iso,
                    "markets": [
                        {
                            "id": "mk-cache-1",
                            "conditionId": "c-1",
                            "question": "Bitcoin Up or Down - 5m",
                            "slug": slug,
                            "outcomes": '["Up", "Down"]',
                            "outcomePrices": '["0.50", "0.50"]',
                            "liquidityNum": 20000.0,
                            "volumeNum": 10000.0,
                            "eventStartTime": start_iso,
                            "endDate": end_iso,
                            "clobTokenIds": '["tok-a", "tok-b"]',
                        }
                    ],
                }
            ]).encode("utf-8")
        return b"[]"

    cli = PolymarketClient(transport=_tx)
    m1 = cli.fetch_crypto_updown_markets(coins=("btc",), intervals=(300,), include_next=False, now=now1)
    assert len(m1) == 1
    assert gamma_calls == 1
    # 55 秒后在同一 5m 窗口内再次查询，必须命中缓存（gamma_calls 不增长，且倒计时实时递减）
    m2 = cli.fetch_crypto_updown_markets(coins=("btc",), intervals=(300,), include_next=False, now=now2)
    assert len(m2) == 1
    assert gamma_calls == 1
    assert m2[0]["seconds_to_expiry"] < m1[0]["seconds_to_expiry"]

    # CLOB 批量抓盘口应通过 1 次 POST /books 同时取回 2 个 token
    books = cli.fetch_clob_books_batch(["tok-a", "tok-b"])
    assert post_books_calls == 1
    assert "tok-a" in books and "tok-b" in books
    assert books["tok-a"]["best_ask"] == 0.51


def test_auto_runner_clob_truth_gate_blocks_gamma_fallback_entries(tmp_path: Path) -> None:
    """启用 prediction_require_clob_l2=True 后，CLOB 离线回退 Gamma 时严禁自动建仓吃滞后水分。"""
    cfg_p = tmp_path / "user_config.json"
    ledger_p = tmp_path / "pred_ledger.json"
    scan_p = tmp_path / "pred_scan.json"
    status_p = tmp_path / "pred_auto_status.json"

    save_runtime_config(
        UserRuntimeConfig(
            prediction_paper_capital_usd=1000.0,
            prediction_auto_enabled=True,
            prediction_auto_min_edge_pct=5.0,
            prediction_require_clob_l2=True,
            prediction_strategy_profile="balanced",
            prediction_alpha_mode="legacy_5m_twap",
        ),
        cfg_p,
    )

    win_ts = 1_796_058_300
    now1 = datetime.fromtimestamp(win_ts + 120, tz=timezone.utc)
    start_iso = datetime.fromtimestamp(win_ts, tz=timezone.utc).isoformat(timespec="seconds")
    end_iso = datetime.fromtimestamp(win_ts + 300, tz=timezone.utc).isoformat(timespec="seconds")
    slug = f"btc-updown-5m-{win_ts}"

    def _poly_no_clob_tx(method: str, url: str, headers: dict, body: bytes | None, timeout: float) -> bytes:
        # 模拟 CLOB 断连超时，仅 Gamma 返回滞后的 50c 快照
        if "clob.polymarket.com" in url or "/book" in url:
            raise TimeoutError("CLOB unreachable")
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        if (qs.get("slug") or [""])[0] == slug:
            return json.dumps([
                {
                    "id": "ev-g1",
                    "slug": slug,
                    "title": "Bitcoin Up or Down - 5m",
                    "closed": False,
                    "endDate": end_iso,
                    "markets": [
                        {
                            "id": "mk-gamma-only",
                            "conditionId": "c-g1",
                            "question": "Bitcoin Up or Down - 5m",
                            "slug": slug,
                            "outcomes": '["Up", "Down"]',
                            "outcomePrices": '["0.50", "0.50"]',
                            "liquidityNum": 20000.0,
                            "volumeNum": 10000.0,
                            "eventStartTime": start_iso,
                            "endDate": end_iso,
                            "clobTokenIds": '["tok-g-yes", "tok-g-no"]',
                        }
                    ],
                }
            ]).encode("utf-8")
        return b"[]"

    def _bn_kline_tx(method: str, url: str, headers: dict, body: bytes | None, timeout: float) -> bytes:
        rows = []
        base_ms = (win_ts - 20 * 60) * 1000
        for i in range(23):
            oms = base_ms + i * 60_000
            op = 96_000.0
            cl = 96_700.0 if oms >= win_ts * 1000 else 96_000.0
            rows.append([oms, str(op), str(cl + 10.0), str(op - 10.0), str(cl), "10.0", oms + 59999])
        return json.dumps(rows).encode("utf-8")

    runner = PredictionAutoRunner(
        runtime_config_path=cfg_p,
        scan_path=scan_p,
        ledger_path=ledger_p,
        status_path=status_p,
        client=PolymarketClient(transport=_poly_no_clob_tx),
        kline_transport=_bn_kline_tx,
    )
    res = runner.run_once(now=now1)
    assert res["ok"] is True
    assert res["clob_l2_count"] == 0
    assert res["clob_health"]["status"] == "CLOB_DEGRADED"
    assert res["skipped_no_clob"] >= 1
    assert len(res["entries"]) == 0  # 真度铁闸生效：绝不吃 Gamma 滞后水分！


def test_online_brier_guard_throttles_kelly_when_lagging_market() -> None:
    """样本 >= 10 且模型 Brier 明显差于市场基准时，必须自动触发防御降仓 0.5x 与 +2.5% Edge 惩罚。"""
    bad_settled = [
        {
            "underlying_symbol": "BTCUSDT",
            "calibrated_prob_side": 0.85,
            "outcome_won": i % 2 == 0,
            "model_brier": 0.34,
            "market_brier": 0.22,
            "pnl_usd": -10.0,
        }
        for i in range(12)
    ]
    assert compute_online_brier_guard({"settled": bad_settled})["sample_count"] == 0
    start = datetime(2024, 1, 1, tzinfo=timezone.utc)
    for i, row in enumerate(bad_settled):
        row.update(official_evidence(i, start + timedelta(minutes=i), pillar="LEGACY_5M", won=row["outcome_won"], price=.56))
        y = float(row["outcome_won"])
        row.update(mid_market_prob_side=0.55, model_brier=round((0.85-y)**2, 4),
                   market_brier=round((0.55-y)**2, 4))
    g_bad = compute_online_brier_guard({"settled": bad_settled})
    assert g_bad["status"] == "DEFENSIVE_THROTTLE"
    assert g_bad["kelly_scale_mult"] == 0.50
    assert g_bad["edge_penalty_pct"] == 2.5

    good_settled = [
        {
            "underlying_symbol": "BTCUSDT",
            "calibrated_prob_side": 0.80,
            "outcome_won": True,
            "model_brier": 0.12,
            "market_brier": 0.25,
            "pnl_usd": 20.0,
        }
        for _ in range(12)
    ]
    assert compute_online_brier_guard({"settled": good_settled})["sample_count"] == 0
    for i, row in enumerate(good_settled):
        row.update(official_evidence(i, start + timedelta(minutes=i), pillar="LEGACY_5M"))
        row.update(mid_market_prob_side=0.5, model_brier=0.04)
    g_good = compute_online_brier_guard({"settled": good_settled})
    assert g_good["status"] == "OUTPERFORMING"
    assert g_good["kelly_scale_mult"] == 1.0
    assert g_good["brier_skill_score"] > 0.4


def test_walkforward_5m_backtest_engine_and_dashboard_backtest_endpoint(tmp_path: Path, monkeypatch) -> None:
    """5m Walk-Forward 回测应严格按 5m 窗口输出完整指标与 10 档校准曲线；看板接口强制 CSRF 保护。"""
    # 生成 600 根合成 1m K 线（约 110 场连续 5m 窗口，含周期波动与偶发跳跃）
    base_ms = 1_796_000_100_000  # 整 5m 对齐
    assert base_ms % 300_000 == 0
    klines: list[dict[str, float]] = []
    px = 90_000.0
    for i in range(600):
        oms = base_ms + i * 60_000
        step = math.sin(i * 0.23) * 0.0014 + (0.0038 if i % 47 == 0 else (-0.0035 if i % 53 == 0 else 0.0))
        op = px
        cl = op * (1.0 + step)
        klines.append({
            "open_ms": float(oms),
            "close_ms": float(oms + 59_999),
            "open": op,
            "high": max(op, cl) * 1.0005,
            "low": min(op, cl) * 0.9995,
            "close": cl,
            "volume": 100.0,
        })
        px = cl

    out_path = tmp_path / "cal_report.json"
    rep = run_crypto_5m_walkforward_backtest(
        symbol="BTCUSDT",
        windows=100,
        min_edge_pct=5.0,
        slippage_bps=120.0,
        klines=klines,
        save_path=out_path,
    )
    assert rep["ok"] is True
    assert rep["windows_evaluated"] >= 90
    assert len(rep["reliability_bins"]) == 10
    assert len(rep["time_buckets"]) == 3
    assert len(rep["threshold_grid"]) >= 3
    assert out_path.is_file()
    assert 0.0 < rep["metrics"]["student_t_brier"] < 0.35

    # 验证 /api/prediction/backtest 的 CSRF 拦截与正常调用
    import quant_system.prediction.calibration_engine as cal_mod

    monkeypatch.setattr(cal_mod, "PREDICTION_CALIBRATION_REPORT_PATH", out_path)
    monkeypatch.setattr(cal_mod, "fetch_binance_1m_history_extended", lambda *_a, **_kw: klines)

    cfg_p = tmp_path / "user_config.json"
    save_runtime_config(UserRuntimeConfig(), cfg_p)
    server = create_server("127.0.0.1", 0, runtime_config_path=cfg_p, secrets_path=tmp_path / "secrets.json")
    th = threading.Thread(target=server.serve_forever, daemon=True)
    th.start()
    try:
        base = f"http://127.0.0.1:{server.server_port}"
        req_bad = urllib.request.Request(
            f"{base}/api/prediction/backtest",
            data=json.dumps({"symbol": "BTCUSDT", "windows": 80}).encode("utf-8"),
            headers={"Content-Type": "application/json", "Origin": base},
            method="POST",
        )
        try:
            urllib.request.urlopen(req_bad, timeout=5)
            assert False, "缺少 CSRF Token 必须被拒"
        except urllib.error.HTTPError as err:
            assert err.code == 403

        req_ok = urllib.request.Request(
            f"{base}/api/prediction/backtest",
            data=json.dumps({"symbol": "BTCUSDT", "windows": 80}).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Origin": base,
                "X-PrismQuant-Token": server.csrf_token,
            },
            method="POST",
        )
        with urllib.request.urlopen(req_ok, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        assert data["ok"] is True
        assert data["symbol"] == "BTCUSDT"
        assert len(data["reliability_bins"]) == 10
    finally:
        server.shutdown()
        server.server_close()
