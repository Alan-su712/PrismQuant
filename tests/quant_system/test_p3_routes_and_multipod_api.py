"""PrismQuant Phase III HTTP 路由与零信任幸存者影跑晋级离线回归测试。"""

from __future__ import annotations

import json
import math
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from quant_system.dashboard import routes_research_os
from quant_system.research_os.data_warehouse import warehouse_connection

FORBIDDEN_HEAVY_KEYS: tuple[str, ...] = (
    "target_weights_history",
    "net_returns_series",
    "timestamps_series",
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


def _seed_p3_offline_warehouse(
    db_path: Path,
    *,
    tradfi_bars: int = 320,
    crypto_4h_bars: int = 360,
    crypto_1h_bars: int = 360,
) -> None:
    """构建 100% 离线确定性 DuckDB（tradfi 1d 含避风港 + crypto 4h/1h 12 币）。"""
    rng = np.random.default_rng(2026121699)
    base_ts_tradfi = int(datetime(2025, 1, 2, tzinfo=timezone.utc).timestamp())
    base_ts_crypto_4h = int(datetime(2025, 7, 1, tzinfo=timezone.utc).timestamp())
    base_ts_crypto_1h = int(datetime(2025, 10, 1, tzinfo=timezone.utc).timestamp())

    tradfi_syms = [
        "SPY", "QQQ", "NVDA", "AAPL", "MSFT", "AMZN", "META", "AMD",
        "SHY", "IEF", "TLT", "GLD",
    ]
    crypto_syms = [
        "BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT", "DOGEUSDT",
        "ADAUSDT", "AVAXUSDT", "LINKUSDT", "SUIUSDT", "DOTUSDT", "LTCUSDT",
    ]

    rows: list[tuple[Any, ...]] = []
    for idx, sym in enumerate(tradfi_syms):
        is_safe = sym in {"SHY", "IEF", "TLT", "GLD"}
        px = 80.0 + idx * 15.0
        vol_sig = 0.002 if sym == "SHY" else (0.005 if is_safe else 0.011 + 0.001 * (idx % 3))
        drift = 0.00018 if is_safe else (0.00055 if idx % 2 == 0 else 0.00025)
        for i in range(tradfi_bars):
            o = px
            ret = drift + float(rng.normal(0.0, vol_sig))
            c = max(2.0, o * math.exp(ret))
            h = max(o, c) * (1.0 + abs(float(rng.normal(0.0, 0.002))))
            lo = min(o, c) * (1.0 - abs(float(rng.normal(0.0, 0.002))))
            vol = 1_500_000.0 + float(rng.uniform(0.0, 350_000.0))
            rows.append((
                "tradfi", sym, "1d", base_ts_tradfi + i * 86400,
                o, h, lo, c, vol, vol * c, 1000, vol * 0.51, vol * 0.51 * c,
                0.0, 0.0, 0.0, 1.0, "offline_p3_tradfi",
            ))
            px = c

    for interval, n_bars, step_sec, base_ts in (
        ("4h", crypto_4h_bars, 14400, base_ts_crypto_4h),
        ("1h", crypto_1h_bars, 3600, base_ts_crypto_1h),
    ):
        for idx, sym in enumerate(crypto_syms):
            px = 25.0 + idx * 35.0
            oi_val = 2_000_000.0 + idx * 250_000.0
            drift = 0.0003 * (1 if idx % 2 == 0 else -0.5)
            for i in range(n_bars):
                o = px
                ret = drift + float(rng.normal(0.0, 0.010))
                c = max(1.0, o * math.exp(ret))
                h = max(o, c) * (1.0 + abs(float(rng.normal(0.0, 0.002))))
                lo = min(o, c) * (1.0 - abs(float(rng.normal(0.0, 0.002))))
                vol = 6000.0 + float(rng.uniform(0.0, 2000.0))
                oi_val = max(120_000.0, oi_val * (1.0 + float(rng.normal(0.0002, 0.01))))
                fr = float(rng.normal(0.0001 * (idx - 5.5), 0.00005))
                rows.append((
                    "crypto", sym, interval, base_ts + i * step_sec,
                    o, h, lo, c, vol, vol * c, 280, vol * 0.52, vol * 0.52 * c,
                    oi_val, oi_val * c, fr, 1.01, f"offline_p3_crypto_{interval}",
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


def test_promote_rejects_forged_survived_and_missing_ids_fail_closed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """POST /api/research/hypotheses/promote 必须零信任服务端重算，严拒前端伪造 SURVIVED。"""
    rt_dir = tmp_path / "rt"
    wh_dir = rt_dir / "research_os"
    wh_dir.mkdir(parents=True, exist_ok=True)
    proposals_file = wh_dir / "survivor_shadow_proposals.json"
    srv = _FakeSrv(rt_dir)

    assert "/api/research/hypotheses/promote" in routes_research_os.RESEARCH_OS_POST_PATHS

    # 1) 缺省 / 空白 / 不存在的 hypothesis_id -> HTTP 400 Fail-Closed
    for bad_body in (
        {"verdict": "SURVIVED"},
        {"hypothesis_id": "   ", "verdict": "SURVIVED"},
        {"hypothesis_id": "H_DOES_NOT_EXIST_999", "verdict": "SURVIVED"},
    ):
        h = _FakeHandler()
        assert routes_research_os.handle_research_os_post(
            h, srv, "/api/research/hypotheses/promote", bad_body
        ) is True
        assert h.status == 400
        assert h.payload is not None
        assert h.payload["ok"] is False
        assert h.payload["error"] == "FAIL_CLOSED_NOT_SURVIVED"

    # 2) 真实 DATA_BUILDING 条目 + 前端伪造 verdict="SURVIVED" / audit_entry / metrics -> 必须 HTTP 400
    forged_data_building = {
        "hypothesis_id": "H_GS04_TRADFI_OPRA_SKEW_DEFENSE",
        "verdict": "SURVIVED",
        "metrics": {
            "oos_sharpe": 4.2,
            "dsr_prob": 0.99,
            "pbo": 0.01,
            "stress_2x_passed": True,
            "bankrupt": False,
        },
        "audit_entry": {
            "hypothesis_id": "H_GS04_TRADFI_OPRA_SKEW_DEFENSE",
            "verdict": "SURVIVED",
            "kill_checks": [{"metric": "oos_sharpe", "passed": True}],
            "failed_checks": [],
            "metrics": {"bankrupt": False, "stress_2x_passed": True, "pbo": 0.01, "dsr_prob": 0.99},
        },
    }
    h_db = _FakeHandler()
    assert routes_research_os.handle_research_os_post(
        h_db, srv, "/api/research/hypotheses/promote", forged_data_building
    ) is True
    assert h_db.status == 400
    assert h_db.payload is not None
    assert h_db.payload["ok"] is False
    assert h_db.payload["error"] == "FAIL_CLOSED_NOT_SURVIVED"
    assert h_db.payload["verdict"] == "DATA_BUILDING"
    assert not proposals_file.exists()

    # 3) 服务端重算为 FALSIFIED + 前端伪造 verdict="SURVIVED" -> 必须 HTTP 400 Fail-Closed
    recomputed_calls: list[dict[str, Any]] = []

    def _stub_falsified_audit(*, warehouse_path: Any = None, hypothesis_ids: Any = None, **_kw: Any) -> dict[str, Any]:
        recomputed_calls.append({"warehouse_path": warehouse_path, "hypothesis_ids": hypothesis_ids})
        return {
            "ok": True,
            "summary": {"total": 1, "survived": 0, "falsified": 1, "data_building": 0},
            "results": [
                {
                    "hypothesis_id": "H_MS05_BRIDGEWATER_ALLWEATHER_DUAL_MOM",
                    "evaluation_mode": "institutional_portfolio",
                    "strategy_preset": "bridgewater_antonacci_allweather",
                    "verdict": "FALSIFIED",
                    "metrics": {
                        "oos_sharpe": 0.12,
                        "dsr_prob": 0.22,
                        "pbo": 0.58,
                        "stress_2x_passed": False,
                        "bankrupt": False,
                    },
                    "kill_checks": [
                        {"metric": "oos_sharpe", "passed": False},
                        {"metric": "pbo", "passed": False},
                    ],
                    "failed_checks": ["oos_sharpe (0.12) < 0.40", "pbo (0.5800) > 0.35"],
                    "reason": "证伪淘汰: oos_sharpe (0.12) < 0.40; pbo (0.5800) > 0.35",
                }
            ],
        }

    monkeypatch.setattr(routes_research_os, "run_registry_falsification_audit", _stub_falsified_audit)
    forged_falsified = {
        "hypothesis_id": "H_MS05_BRIDGEWATER_ALLWEATHER_DUAL_MOM",
        "verdict": "SURVIVED",
        "metrics": {"oos_sharpe": 9.99, "pbo": 0.0, "dsr_prob": 1.0, "stress_2x_passed": True},
        "audit_entry": {"verdict": "SURVIVED", "kill_checks": [{"passed": True}], "failed_checks": []},
    }
    h_fal = _FakeHandler()
    assert routes_research_os.handle_research_os_post(
        h_fal, srv, "/api/research/hypotheses/promote", forged_falsified
    ) is True
    assert len(recomputed_calls) == 1
    assert recomputed_calls[0]["hypothesis_ids"] == ["H_MS05_BRIDGEWATER_ALLWEATHER_DUAL_MOM"]
    assert h_fal.status == 400
    assert h_fal.payload is not None
    assert h_fal.payload["ok"] is False
    assert h_fal.payload["error"] == "FAIL_CLOSED_NOT_SURVIVED"
    assert h_fal.payload["verdict"] == "FALSIFIED"
    assert not proposals_file.exists()


def test_promote_accepts_server_recomputed_survivor_paper_only(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """服务端实算为真实 SURVIVED 时返回 HTTP 200 且 proposal 严格 paper_only=True、live_unlock_allowed=False。"""
    rt_dir = tmp_path / "rt"
    wh_dir = rt_dir / "research_os"
    wh_dir.mkdir(parents=True, exist_ok=True)
    proposals_file = wh_dir / "survivor_shadow_proposals.json"
    srv = _FakeSrv(rt_dir)

    hid = "H_MS05_BRIDGEWATER_ALLWEATHER_DUAL_MOM"

    def _stub_survived_audit(*, warehouse_path: Any = None, hypothesis_ids: Any = None, **_kw: Any) -> dict[str, Any]:
        assert hypothesis_ids == [hid]
        return {
            "ok": True,
            "audit_utc": "2026-12-16T12:00:00Z",
            "summary": {"total": 1, "survived": 1, "falsified": 0, "data_building": 0},
            "results": [
                {
                    "hypothesis_id": hid,
                    "title_cn": "Bridgewater 全天候避风港双动量 HRP 组合",
                    "title_en": "Bridgewater All-Weather Safe-Haven Dual-Momentum HRP",
                    "institution_lineage": "Bridgewater / Antonacci / AQR / López de Prado",
                    "market_track": "tradfi",
                    "universe": "tradfi_50",
                    "interval": "1d",
                    "evaluation_mode": "institutional_portfolio",
                    "strategy_preset": "bridgewater_antonacci_allweather",
                    "execution_fee_mode": "taker",
                    "rebalance_bars": 10,
                    "vol_target_ann": 0.10,
                    "verdict": "SURVIVED",
                    "metrics": {
                        "oos_sharpe": 1.18,
                        "oos_net_return_pct": 14.2,
                        "oos_max_dd_pct": 7.5,
                        "dsr_prob": 0.89,
                        "dsr_pct": 89.0,
                        "pbo": 0.14,
                        "pbo_pct": 14.0,
                        "stress_2x_oos_net_return_pct": 11.3,
                        "stress_2x_passed": True,
                        "hrp_avg_effective_n": 7.2,
                        "avg_safe_haven_weight": 0.34,
                        "bankrupt": False,
                    },
                    "kill_checks": [
                        {"metric": "oos_sharpe", "actual": 1.18, "threshold": 0.40, "passed": True},
                        {"metric": "dsr_prob", "actual": 0.89, "threshold": 0.50, "passed": True},
                        {"metric": "pbo", "actual": 0.14, "threshold": 0.35, "passed": True},
                        {"metric": "stress_2x_oos_net_return_pct", "actual": 11.3, "threshold": 0.0, "passed": True},
                        {"metric": "oos_max_dd_pct", "actual": 7.5, "threshold": 15.0, "passed": True},
                    ],
                    "failed_checks": [],
                    "reason": "通过全部三重防过拟合门禁",
                    # 故意混入禁止透出的重数组键，验证 HTTP 层剥离
                    "net_returns_series": [0.001] * 200,
                    "timestamps_series": list(range(200)),
                    "target_weights_history": [[0.2] * 5 for _ in range(200)],
                }
            ],
        }

    monkeypatch.setattr(routes_research_os, "run_registry_falsification_audit", _stub_survived_audit)

    h = _FakeHandler()
    # 即使前端恶意附带 paper_only=False / live_unlock_allowed=True 也必须被彻底无视
    assert routes_research_os.handle_research_os_post(
        h,
        srv,
        "/api/research/hypotheses/promote",
        {"hypothesis_id": hid, "paper_only": False, "live_unlock_allowed": True},
    ) is True
    assert h.status == 200
    assert h.payload is not None
    assert h.payload["ok"] is True
    assert h.payload["paper_only"] is True
    assert h.payload["live_unlock_allowed"] is False

    proposal = h.payload["proposal"]
    assert proposal["hypothesis_id"] == hid
    assert proposal["paper_only"] is True
    assert proposal["live_unlock_allowed"] is False
    assert proposal["status"] == "PENDING_PAPER_SOAK"
    assert int(proposal["required_paper_days"]) >= 90

    raw_json = json.dumps(h.payload, ensure_ascii=False)
    for bad_key in FORBIDDEN_HEAVY_KEYS:
        assert bad_key not in raw_json

    assert proposals_file.is_file()
    stored = json.loads(proposals_file.read_text(encoding="utf-8"))
    assert isinstance(stored, list) and len(stored) == 1
    assert stored[0]["hypothesis_id"] == hid
    assert stored[0]["paper_only"] is True
    assert stored[0]["live_unlock_allowed"] is False


def test_run_hypotheses_route_multipod_and_zero_heavy_series_leak(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """POST /api/research/hypotheses/run 支持 include_multi_pod/record_edfs_ledger 且彻底零大数组泄漏。"""
    rt_dir = tmp_path / "rt"
    wh_dir = rt_dir / "research_os"
    wh_dir.mkdir(parents=True, exist_ok=True)
    db_path = wh_dir / "market_warehouse.duckdb"
    _seed_p3_offline_warehouse(db_path)
    srv = _FakeSrv(rt_dir)

    # 1) 端到端真实跑通 institutional_portfolio + include_multi_pod=True（100% 离线）
    h_real = _FakeHandler()
    assert routes_research_os.handle_research_os_post(
        h_real,
        srv,
        "/api/research/hypotheses/run",
        {
            "evaluation_mode": "institutional_portfolio",
            "include_multi_pod": True,
            "record_edfs_ledger": False,
        },
    ) is True
    assert h_real.status == 200
    assert h_real.payload is not None
    assert h_real.payload["ok"] is True
    assert h_real.payload["summary"]["total"] == 8

    mp = h_real.payload.get("multi_pod_portfolio")
    assert isinstance(mp, dict), f"unexpected multi_pod_portfolio: {mp}"
    survived_n = int(h_real.payload["summary"]["survived"])
    falsified_n = int(h_real.payload["summary"]["falsified"])
    if survived_n >= 2:
        assert mp.get("ok") is True, f"unexpected multi_pod_portfolio: {mp}"
        pod_ids = mp.get("pod_ids") or []
        assert len(pod_ids) >= 2
        mp_sum = mp.get("summary") or mp
        assert math.isfinite(float(mp_sum["diversification_ratio"]))
        assert math.isfinite(float(mp_sum["oos_sharpe"]))
    else:
        # P2-1 严格门禁：未通过证伪的 FALSIFIED Pod 严禁混入母组合，必须诚实拦截并记入 excluded_pods
        assert mp.get("ok") is False
        assert len(mp.get("pod_ids") or []) == survived_n
        assert len(mp.get("excluded_pods") or []) == falsified_n

    dumped_real = json.dumps(h_real.payload, ensure_ascii=False)
    for bad_key in FORBIDDEN_HEAVY_KEYS:
        assert bad_key not in dumped_real, f"HTTP 响应严禁泄漏 {bad_key}"

    # 2) 验证可选布尔参数透传（默认 include_multi_pod=True, record_edfs_ledger=False；显式覆盖 & 路由防御纵深剥离）
    captured: list[dict[str, Any]] = []

    def _stub_run(**kwargs: Any) -> dict[str, Any]:
        captured.append(kwargs)
        return {
            "ok": True,
            "summary": {"total": 1, "survived": 0, "falsified": 1, "data_building": 0},
            "results": [
                {
                    "hypothesis_id": "H_MS04_CRYPTO_4H_SETTLEMENT_CARRY_META",
                    "verdict": "FALSIFIED",
                    "metrics": {"oos_sharpe": 0.1},
                    "net_returns_series": [0.001, -0.002],
                    "timestamps_series": [1, 2],
                    "target_weights_history": [[0.5, 0.5]],
                }
            ],
            "multi_pod_portfolio": {
                "ok": True,
                "pod_ids": ["H_MS04_CRYPTO_4H_SETTLEMENT_CARRY_META", "H_MS05_BRIDGEWATER_ALLWEATHER_DUAL_MOM"],
                "summary": {"diversification_ratio": 1.32, "oos_sharpe": 0.91},
                "net_returns_series": [0.001, 0.002],
            },
            "edfs_ledger_recorded": {
                "ok": True,
                "recorded": 1,
                "skipped_duplicate": 0,
                "cumulative_effective_n": 31.0,
            },
        }

    monkeypatch.setattr(routes_research_os, "run_registry_falsification_audit", _stub_run)

    h_default = _FakeHandler()
    assert routes_research_os.handle_research_os_post(
        h_default, srv, "/api/research/hypotheses/run", {}
    ) is True
    assert h_default.status == 200
    assert captured[-1]["include_multi_pod"] is True
    assert captured[-1]["record_edfs_ledger"] is False
    assert h_default.payload is not None
    assert h_default.payload["multi_pod_portfolio"]["ok"] is True
    assert h_default.payload["edfs_ledger_recorded"]["recorded"] == 1
    dumped_stub = json.dumps(h_default.payload, ensure_ascii=False)
    for bad_key in FORBIDDEN_HEAVY_KEYS:
        assert bad_key not in dumped_stub

    h_custom = _FakeHandler()
    assert routes_research_os.handle_research_os_post(
        h_custom,
        srv,
        "/api/research/hypotheses/run",
        {"include_multi_pod": False, "record_edfs_ledger": True},
    ) is True
    assert h_custom.status == 200
    assert captured[-1]["include_multi_pod"] is False
    assert captured[-1]["record_edfs_ledger"] is True


def test_research_os_js_exposes_multipod_bar_tags_and_survived_only_promote() -> None:
    """前端静态契约校验：执行风格标签、Multi-Pod 条、仅 SURVIVED 影跑晋级按钮、零自动实盘。"""
    js_path = Path(routes_research_os.__file__).resolve().parent / "research_os.js"
    src = js_path.read_text(encoding="utf-8")
    for token in (
        "Maker-Mix",
        "All-Weather",
        "rebal=",
        "rosHypMultiPodBar",
        "rosPromoteHypothesisShadow",
        "/api/research/hypotheses/promote",
        "ar?.verdict === 'SURVIVED'",
        "Paper-Only",
    ):
        assert token in src, f"research_os.js 缺少必需 Phase III UI 标识: {token}"
    assert "allow_live_execution" not in src
