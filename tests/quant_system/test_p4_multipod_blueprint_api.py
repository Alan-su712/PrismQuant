"""PrismQuant Phase IV 正交双核母组合蓝图服务、HTTP GET 路由与看板 UI 离线回归测试。"""

from __future__ import annotations

import json
import math
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from quant_system.dashboard import routes_research_os
from quant_system.research_os import multi_pod_service
from quant_system.research_os.data_warehouse import warehouse_connection
from quant_system.research_os.multi_pod_service import build_orthogonal_dual_pod_blueprint

FORBIDDEN_BLUEPRINT_ARRAY_KEYS: tuple[str, ...] = (
    "net_returns_series",
    "timestamps_series",
    "portfolio_returns",
    "equity_curve",
    "pod_weights_history",
    "aligned_timestamps",
    "target_weights_history",
)

REQUIRED_POD_CARD_KEYS: tuple[str, ...] = (
    "hypothesis_id",
    "institution_lineage",
    "market_track",
    "interval",
    "execution_fee_mode",
    "oos_sharpe",
    "oos_max_dd_pct",
    "dsr_pct",
    "pbo_pct",
    "stress_2x_passed",
)


class _FakeSrv:
    def __init__(self, rt_dir: Path) -> None:
        self.runtime_config_path = rt_dir / "runtime_config.json"
        self.secrets_path = rt_dir / "secrets.json"


class _FakeHandler:
    def __init__(self) -> None:
        self.status: int | None = None
        self.payload: dict[str, Any] | None = None

    def _send_json(self, payload: dict[str, Any], status: int = 200) -> None:
        self.status = status
        self.payload = payload


def _seed_p4_cross_market_warehouse(
    db_path: Path,
    *,
    tradfi_bars: int = 340,
    crypto_4h_bars: int = 420,
    crypto_1h_bars: int = 360,
) -> None:
    """构建 100% 离线确定性跨市场 DuckDB（美股日线含 SHY/IEF/TLT/GLD + 独立加密 4h/1h 12 币）。

    美股风险标的共享显著市场因子以自然复现 H_MS01/H_MS05 同市场高共线性，
    加密轨道采用完全独立随机因子以复现跨市场近零相关正交结构。
    """
    rng_us = np.random.default_rng(2026121601)
    rng_cr = np.random.default_rng(2026121699)

    base_ts_tradfi = int(datetime(2025, 1, 2, tzinfo=timezone.utc).timestamp())
    # 让加密 4h 与美股尾部形成约 70 天真实跨市场共同重叠期（异步起始）
    base_ts_crypto_4h = base_ts_tradfi + (tradfi_bars - 72) * 86400
    base_ts_crypto_1h = base_ts_tradfi + (tradfi_bars - 16) * 86400

    tradfi_syms = [
        "SPY", "QQQ", "NVDA", "AAPL", "MSFT", "AMZN", "META", "AMD",
        "SHY", "IEF", "TLT", "GLD",
    ]
    crypto_syms = [
        "BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT", "DOGEUSDT",
        "ADAUSDT", "AVAXUSDT", "LINKUSDT", "SUIUSDT", "DOTUSDT", "LTCUSDT",
    ]

    # 共享美股市场脉冲（带温和正向趋势），确保美股趋势型 Pod 之间高度相关
    us_mkt_factor = 0.0007 + rng_us.normal(0.0, 0.0095, size=tradfi_bars)
    rows: list[tuple[Any, ...]] = []

    for idx, sym in enumerate(tradfi_syms):
        is_safe = sym in {"SHY", "IEF", "TLT", "GLD"}
        px = 90.0 + idx * 14.0
        beta = 0.05 if sym == "SHY" else (0.12 if is_safe else 0.92 + 0.05 * (idx % 3))
        idio_vol = 0.0012 if sym == "SHY" else (0.0040 if is_safe else 0.0045)
        alpha = 0.00015 if is_safe else 0.00025 * (1.0 + 0.1 * (idx % 4))
        for i in range(tradfi_bars):
            o = px
            ret = alpha + beta * float(us_mkt_factor[i]) + float(rng_us.normal(0.0, idio_vol))
            c = max(2.0, o * math.exp(ret))
            h = max(o, c) * (1.0 + abs(float(rng_us.normal(0.0, 0.002))))
            lo = min(o, c) * (1.0 - abs(float(rng_us.normal(0.0, 0.002))))
            vol = 1_800_000.0 + float(rng_us.uniform(0.0, 300_000.0))
            rows.append((
                "tradfi", sym, "1d", base_ts_tradfi + i * 86400,
                o, h, lo, c, vol, vol * c, 1200, vol * 0.51, vol * 0.51 * c,
                0.0, 0.0, 0.0, 1.0, "offline_p4_tradfi",
            ))
            px = c

    for interval, n_bars, step_sec, base_ts in (
        ("4h", crypto_4h_bars, 14400, base_ts_crypto_4h),
        ("1h", crypto_1h_bars, 3600, base_ts_crypto_1h),
    ):
        cr_mkt_factor = rng_cr.normal(0.00015, 0.007, size=n_bars)
        for idx, sym in enumerate(crypto_syms):
            px = 20.0 + idx * 32.0
            oi_val = 2_200_000.0 + idx * 200_000.0
            drift = 0.00035 if idx % 2 == 0 else -0.00015
            for i in range(n_bars):
                o = px
                ret = drift + 0.65 * float(cr_mkt_factor[i]) + float(rng_cr.normal(0.0, 0.0085))
                c = max(1.0, o * math.exp(ret))
                h = max(o, c) * (1.0 + abs(float(rng_cr.normal(0.0, 0.002))))
                lo = min(o, c) * (1.0 - abs(float(rng_cr.normal(0.0, 0.002))))
                vol = 6500.0 + float(rng_cr.uniform(0.0, 1800.0))
                oi_val = max(120_000.0, oi_val * (1.0 + float(rng_cr.normal(0.0002, 0.01))))
                fr = float(rng_cr.normal(0.00012 * (idx - 5.5), 0.00004))
                rows.append((
                    "crypto", sym, interval, base_ts + i * step_sec,
                    o, h, lo, c, vol, vol * c, 320, vol * 0.52, vol * 0.52 * c,
                    oi_val, oi_val * c, fr, 1.01, f"offline_p4_crypto_{interval}",
                ))
                px = c

    with warehouse_connection(db_path) as con:
        con.executemany(
            """
            INSERT OR REPLACE INTO rich_bars (
                market, symbol, interval, ts, o, h, l, c, v, qv,
                trades, tbv, tbqv, oi, oi_usd, funding_rate, taker_ls_ratio, source
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )


def _install_deterministic_p4_pod_reports(monkeypatch: pytest.MonkeyPatch) -> None:
    """注入确定性机构回测报告夹具（保留真实 DuckDB 读取、真实 kill_criteria 证伪筛选与真实 IS-only 正交去共线）。

    - H_MS05 (bridgewater_antonacci_allweather, tradfi) 与 H_MS01 (aqr_man_hrp_vol_trend, tradfi) 均通过真实 kill_criteria
      且收益高度共线 (r > 0.9)，用于验证 IS-only 去共线剔除低 IS 分冗余美股 Pod；
    - H_MS04 (lopez_meta_crypto_carry_trend, crypto 4h) 通过真实 kill_criteria 且与美股正交，用于验证跨市场保留双轨；
    - 其余机构策略返回真实未通过证伪/破产报告，用于验证 P0-Q2 门禁将其诚实拦入 excluded_pods 绝不进入候选池。
    """
    from quant_system.research_os import delta_neutral_carry_engine as dn_mod

    rng_us = np.random.default_rng(2026121801)
    rng_cr = np.random.default_rng(2026121802)

    n_us = 260
    base_ts_us = int(datetime(2025, 3, 1, tzinfo=timezone.utc).timestamp())
    ts_us = [base_ts_us + i * 86400 for i in range(n_us)]
    rets_us_main = (0.00095 + rng_us.normal(0.0, 0.0055, size=n_us)).tolist()
    # 与主美股高度共线（r > 0.92）但 IS Sharpe 更低
    rets_us_collinear = [
        float(0.95 * r + float(rng_us.normal(-0.00015, 0.0014))) for r in rets_us_main
    ]

    # 加密 4h 序列：尾部与美股形成 ~95 天共同重叠期且与美股收益近零相关
    n_cr_bars = 570  # 95 天 * 6 根/天
    base_ts_cr = base_ts_us + (n_us - 95) * 86400
    ts_cr = [base_ts_cr + i * 14400 for i in range(n_cr_bars)]
    rets_cr = (0.00028 + rng_cr.normal(0.0, 0.0032, size=n_cr_bars)).tolist()

    def _survived_report(
        *,
        preset: str,
        is_sharpe: float,
        oos_sharpe: float,
        rets: list[float],
        ts_list: list[int],
        periods_per_year: float,
        fee_mode: str,
    ) -> dict[str, Any]:
        return {
            "ok": True,
            "strategy_preset": preset,
            "execution_fee_mode": fee_mode,
            "periods_per_year": periods_per_year,
            "oos_split_idx": int(len(rets) * 0.8),
            "net_returns_series": list(rets),
            "timestamps_series": list(ts_list),
            "bankrupt": False,
            "summary": {
                "is_sharpe": is_sharpe,
                "oos_sharpe": oos_sharpe,
                "oos_net_return_pct": 14.5,
                "oos_max_dd_pct": 7.5,
                "oos_calmar": 1.8,
                "hrp_avg_effective_n": 6.2,
                "ortho_corr_before": 0.45,
                "ortho_corr_after": 0.12,
                "meta_avg_bet_size": 0.65,
                "avg_safe_haven_weight": 0.28,
                "bankrupt": False,
            },
            "dsr": {"ok": True, "dsr_prob": 0.96, "dsr_pct": 96.0},
            "cscv_pbo": {"ok": True, "pbo": 0.12, "pbo_pct": 12.0},
            "stress_2x": {
                "passed": True,
                "bankrupt": False,
                "oos_net_return_pct": 10.2,
                "oos_sharpe": max(0.8, oos_sharpe - 0.25),
            },
        }

    def _falsified_report(
        *,
        preset: str,
        rets: list[float],
        ts_list: list[int],
        bankrupt: bool = False,
    ) -> dict[str, Any]:
        return {
            "ok": True,
            "strategy_preset": preset,
            "execution_fee_mode": "taker",
            "periods_per_year": 252.0,
            "oos_split_idx": int(len(rets) * 0.8),
            "net_returns_series": list(rets),
            "timestamps_series": list(ts_list),
            "bankrupt": bankrupt,
            "summary": {
                "is_sharpe": 0.4,
                "oos_sharpe": -0.35,
                "oos_net_return_pct": -12.0,
                "oos_max_dd_pct": 38.0,
                "oos_calmar": -0.3,
                "bankrupt": bankrupt,
            },
            "dsr": {"ok": True, "dsr_prob": 0.18, "dsr_pct": 18.0},
            "cscv_pbo": {"ok": True, "pbo": 0.85, "pbo_pct": 85.0},
            "stress_2x": {
                "passed": False,
                "bankrupt": bankrupt,
                "oos_net_return_pct": -28.0,
                "oos_sharpe": -0.8,
            },
        }

    def _fake_inst_bt(panel: Any, **kwargs: Any) -> dict[str, Any]:
        preset = str(kwargs.get("strategy_preset") or "")
        fee_mode = str(kwargs.get("execution_fee_mode") or "maker_mixed")
        if preset == "bridgewater_antonacci_allweather":
            return _survived_report(
                preset=preset,
                is_sharpe=1.95,
                oos_sharpe=1.55,
                rets=rets_us_main,
                ts_list=ts_us,
                periods_per_year=252.0,
                fee_mode=fee_mode,
            )
        if preset == "aqr_man_hrp_vol_trend":
            return _survived_report(
                preset=preset,
                is_sharpe=1.35,
                oos_sharpe=1.25,
                rets=rets_us_collinear,
                ts_list=ts_us,
                periods_per_year=252.0,
                fee_mode=fee_mode,
            )
        if preset == "lopez_meta_crypto_carry_trend":
            return _survived_report(
                preset=preset,
                is_sharpe=1.70,
                oos_sharpe=1.40,
                rets=rets_cr,
                ts_list=ts_cr,
                periods_per_year=365.0,
                fee_mode=fee_mode,
            )
        return _falsified_report(
            preset=preset,
            rets=rets_us_collinear,
            ts_list=ts_us,
            bankrupt=(preset == "twosigma_ortho_multi_alpha"),
        )

    def _fake_dn_bt(panel: Any, **kwargs: Any) -> dict[str, Any]:
        return _falsified_report(
            preset="delta_neutral_funding_carry",
            rets=rets_cr,
            ts_list=ts_cr,
            bankrupt=False,
        )

    monkeypatch.setattr(multi_pod_service, "run_institutional_portfolio_backtest", _fake_inst_bt)
    monkeypatch.setattr(dn_mod, "run_delta_neutral_carry_backtest", _fake_dn_bt)


def test_build_orthogonal_dual_pod_blueprint_offline_end_to_end(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """端到端离线验证：严格 SURVIVED 证伪/偿付拦截进 excluded_pods、IS-only 去共线剔除冗余美股 Pod、DR >= 1.0、零大数组泄漏。"""
    db_path = tmp_path / "p4_cross_market.duckdb"
    _seed_p4_cross_market_warehouse(db_path)
    _install_deterministic_p4_pod_reports(monkeypatch)

    bp = build_orthogonal_dual_pod_blueprint(
        warehouse_path=db_path,
        max_corr=0.55,
        ledger_path=tmp_path / "unused_edfs_ledger.csv",
    )

    assert bp["ok"] is True, f"blueprint failed: {bp}"
    assert bp["paper_only"] is True
    assert bp["live_unlock_allowed"] is False
    assert bp["required_paper_days"] == 90
    assert isinstance(bp["generated_utc"], str) and bp["generated_utc"].endswith("Z")
    assert bp["max_corr_threshold"] == pytest.approx(0.55)

    candidates = bp["candidate_pod_ids"]
    selected = bp["selected_pod_ids"]
    dropped = bp["dropped_collinear_pods"]
    excluded = bp.get("excluded_pods") or []
    assert len(excluded) >= 1, "未通过证伪或破产 Pod 必须诚实拦入 excluded_pods"
    assert all(e.get("verdict") != "SURVIVED" or e.get("bankrupt") for e in excluded)
    assert len(candidates) >= 3
    assert len(selected) >= 2
    assert len(dropped) >= 1, f"应自动剔除高相关冗余美股 Pod，实际 dropped={dropped}"
    assert len(selected) + len(dropped) == len(candidates)

    for item in dropped:
        assert item["pod_id"] in candidates
        assert item["conflicted_with"] in selected
        assert abs(float(item["corr"])) > 0.55

    # 验证跨市场正交精选同时保留了 tradfi 与 crypto 轨道
    tracks = {card["market_track"] for card in bp["pod_details"]}
    assert "tradfi" in tracks and "crypto" in tracks
    assert all(card.get("verdict") == "SURVIVED" and card.get("bankrupt") is False for card in bp["pod_details"])

    # 精选相关矩阵非对角元素严格满足 |r| <= max_corr
    corr_mat = bp["pod_correlation_matrix"]
    for pi in selected:
        assert pi in corr_mat
        for pj in selected:
            r_ij = float(corr_mat[pi][pj])
            assert math.isfinite(r_ij)
            if pi != pj:
                assert abs(r_ij) <= 0.55 + 1e-4

    # Choueifaty-Coignard 分散增益恒 >= 1.0，实时因果配比非负且归一
    assert math.isfinite(float(bp["diversification_ratio"]))
    assert float(bp["diversification_ratio"]) >= 1.0
    weights = bp["current_causal_pod_weights"]
    assert set(weights.keys()) == set(selected)
    assert all(float(w) >= 0.0 for w in weights.values())
    assert sum(float(w) for w in weights.values()) == pytest.approx(1.0, abs=1e-3)

    # 共同重叠期主口径审计与全并集摘要均完整
    ov = bp["overlap_only_audit"]
    assert ov["ok"] is True
    assert int(ov["overlap_days"]) >= 10
    assert int(ov["overlap_oos_bars"]) >= 2
    for key in ("oos_sharpe", "oos_net_return_pct", "oos_max_dd_pct", "full_sharpe", "diversification_ratio"):
        assert ov[key] is not None and math.isfinite(float(ov[key]))
    assert float(ov["diversification_ratio"]) >= 1.0
    assert isinstance(ov["dsr"], dict) and "dsr_prob" in ov["dsr"]
    assert isinstance(ov["cscv_pbo"], dict)

    fu = bp["full_union_summary"]
    assert int(fu["aligned_bars"]) >= int(ov["overlap_days"])
    assert math.isfinite(float(fu["diversification_ratio"])) and float(fu["diversification_ratio"]) >= 1.0

    # 每个入选 Pod 精简标量卡字段齐全
    assert len(bp["pod_details"]) == len(selected)
    for card in bp["pod_details"]:
        for key in REQUIRED_POD_CARD_KEYS:
            assert key in card, f"pod card missing {key}"
        assert isinstance(card["stress_2x_passed"], bool)

    # 严格纯 JSON 序列化且彻底零大数组键泄漏
    raw_json = json.dumps(bp, ensure_ascii=False)
    for bad_key in FORBIDDEN_BLUEPRINT_ARRAY_KEYS:
        assert bad_key not in raw_json, f"蓝图严禁泄漏重型数组键 {bad_key}"


def test_build_blueprint_insufficient_pods_returns_safe_paper_only_error(tmp_path: Path) -> None:
    """空仓/不足 2 个可用机构 Pod 时优雅返回 ok=False 且严守 Paper-Only、绝不建库。"""
    missing_db = tmp_path / "does_not_exist.duckdb"
    res = build_orthogonal_dual_pod_blueprint(
        warehouse_path=missing_db,
        ledger_path=tmp_path / "unused_edfs_ledger.csv",
    )
    assert res["ok"] is False
    assert res["paper_only"] is True
    assert res["live_unlock_allowed"] is False
    assert res["required_paper_days"] == 90
    assert "不足 2 个" in res["error"]
    assert res["selected_pod_ids"] == []
    assert not missing_db.exists()


def test_get_blueprint_route_http_200_clamp_and_strip_heavy_arrays(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """GET /api/research/multi-pod/blueprint 路由契约、max_corr 钳制、纵深剥离与无 500 容错。"""
    assert "/api/research/multi-pod/blueprint" in routes_research_os.RESEARCH_OS_GET_PATHS

    rt_dir = tmp_path / "rt"
    wh_dir = rt_dir / "research_os"
    wh_dir.mkdir(parents=True, exist_ok=True)
    db_path = wh_dir / "market_warehouse.duckdb"
    srv = _FakeSrv(rt_dir)

    # 1) 空仓数据不足 -> 优雅返回 HTTP 200 带 ok=False（绝不 500）
    h_empty = _FakeHandler()
    assert routes_research_os.handle_research_os_get(
        h_empty, srv, "/api/research/multi-pod/blueprint", {}
    ) is True
    assert h_empty.status == 200
    assert h_empty.payload is not None
    assert h_empty.payload["ok"] is False
    assert h_empty.payload["paper_only"] is True
    assert h_empty.payload["live_unlock_allowed"] is False

    # 2) 真实离线 DuckDB + 确定性机构报告端到端 HTTP 200 验证
    _seed_p4_cross_market_warehouse(db_path)
    _install_deterministic_p4_pod_reports(monkeypatch)
    h_real = _FakeHandler()
    assert routes_research_os.handle_research_os_get(
        h_real, srv, "/api/research/multi-pod/blueprint", {"max_corr": ["0.55"]}
    ) is True
    assert h_real.status == 200
    assert h_real.payload is not None
    assert h_real.payload["ok"] is True
    assert h_real.payload["paper_only"] is True
    assert h_real.payload["live_unlock_allowed"] is False
    assert float(h_real.payload["diversification_ratio"]) >= 1.0
    assert h_real.payload["overlap_only_audit"]["ok"] is True
    raw_real = json.dumps(h_real.payload, ensure_ascii=False)
    for bad_key in FORBIDDEN_BLUEPRINT_ARRAY_KEYS:
        assert bad_key not in raw_real

    # 3) max_corr 钳制 [0.20, 0.95] + 纵深剥离重数组 + 强制覆写 paper_only / live_unlock_allowed
    captured_mc: list[float] = []

    def _stub_bp(*, warehouse_path: Any = None, max_corr: float = 0.55, **_kw: Any) -> dict[str, Any]:
        captured_mc.append(float(max_corr))
        return {
            "ok": True,
            "paper_only": False,
            "live_unlock_allowed": True,
            "selected_pod_ids": ["H_MS04_CRYPTO_4H_SETTLEMENT_CARRY_META", "H_MS05_BRIDGEWATER_ALLWEATHER_DUAL_MOM"],
            "diversification_ratio": 1.38,
            "overlap_only_audit": {
                "ok": True,
                "overlap_days": 90,
                "oos_sharpe": 1.42,
                "portfolio_returns": [0.001] * 90,
            },
            "net_returns_series": [0.002] * 90,
            "timestamps_series": list(range(90)),
            "equity_curve": [1.0] * 90,
            "pod_weights_history": [[0.5, 0.5]] * 90,
            "aligned_timestamps": list(range(90)),
            "target_weights_history": [[0.5, 0.5]] * 90,
        }

    monkeypatch.setattr(routes_research_os, "build_orthogonal_dual_pod_blueprint", _stub_bp)

    for qs, expected_mc in (
        ({}, 0.55),
        ({"max_corr": ["0.05"]}, 0.20),
        ({"max_corr": ["1.90"]}, 0.95),
        ({"max_corr": ["bad_val"]}, 0.55),
        ({"max_corr": ["nan"]}, 0.55),
    ):
        h = _FakeHandler()
        assert routes_research_os.handle_research_os_get(
            h, srv, "/api/research/multi-pod/blueprint", qs
        ) is True
        assert h.status == 200
        assert captured_mc[-1] == pytest.approx(expected_mc)
        assert h.payload is not None
        assert h.payload["paper_only"] is True
        assert h.payload["live_unlock_allowed"] is False
        dumped = json.dumps(h.payload, ensure_ascii=False)
        for bad_key in FORBIDDEN_BLUEPRINT_ARRAY_KEYS:
            assert bad_key not in dumped, f"HTTP 路由纵深剥离遗漏 {bad_key}"

    # 4) 底层异常也不得 500 崩溃
    def _boom(**_kw: Any) -> dict[str, Any]:
        raise RuntimeError("simulated warehouse read failure")

    monkeypatch.setattr(routes_research_os, "build_orthogonal_dual_pod_blueprint", _boom)
    h_err = _FakeHandler()
    assert routes_research_os.handle_research_os_get(
        h_err, srv, "/api/research/multi-pod/blueprint", {}
    ) is True
    assert h_err.status == 200
    assert h_err.payload is not None
    assert h_err.payload["ok"] is False
    assert h_err.payload["paper_only"] is True
    assert h_err.payload["live_unlock_allowed"] is False
    assert "RuntimeError" in h_err.payload["error"]


def test_research_os_js_blueprint_ui_contract_and_xss_safety() -> None:
    """前端静态契约：正交多核母组合蓝图按钮/条、GET 路由、_esc 防 XSS 与零实盘开关。"""
    js_path = Path(routes_research_os.__file__).resolve().parent / "research_os.js"
    src = js_path.read_text(encoding="utf-8")
    for token in (
        "btnRosBlueprintLoad",
        "rosLoadMultiPodBlueprint",
        "/api/research/multi-pod/blueprint",
        "rosHypBlueprintBar",
        "正交多核母组合蓝图 (Paper-Only)",
        "overlap_only_audit",
        "current_causal_pod_weights",
        "dropped_collinear_pods",
        "diversification_ratio",
    ):
        assert token in src, f"research_os.js 缺少 Phase IV 蓝图 UI 标识: {token}"
    assert "allow_live_execution" not in src
