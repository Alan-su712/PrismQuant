"""PrismQuant 商业化发行元数据、安全响应头、双自研内核 HTTP API 与 CLI 基准端到端验收测试。"""

from __future__ import annotations

import json
import tomllib
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from quant_system.__main__ import main as cli_main
from quant_system.dashboard.server import create_server

REPO_ROOT = Path(__file__).resolve().parents[2]


def _start_isolated_dashboard(tmp_path: Path):
    srv = create_server(
        "127.0.0.1",
        0,
        status_path=tmp_path / "status.json",
        paper_ledger_path=tmp_path / "paper.json",
        live_ledger_path=tmp_path / "live.json",
        validation_path=tmp_path / "val.json",
        kill_switch_path=tmp_path / "KILL_SWITCH",
        logs_dir=tmp_path / "logs",
        risk_radar_path=tmp_path / "radar.json",
        h19_watchlist_path=tmp_path / "h19.json",
        options_snapshots_dir=tmp_path / "opts",
        runtime_config_path=tmp_path / "user_config.json",
        secrets_path=tmp_path / "secrets.dpapi.json",
    )
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    return srv, thread


def _assert_security_headers(headers) -> None:
    assert headers.get("X-Content-Type-Options") == "nosniff"
    assert headers.get("X-Frame-Options") == "DENY"
    assert headers.get("Referrer-Policy") == "same-origin"


def _post_json(url: str, payload: dict, *, port: int, headers: dict[str, str] | None = None) -> tuple[int, dict, object]:
    req_headers = {
        "Content-Type": "application/json",
        "Origin": f"http://127.0.0.1:{port}",
    }
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers=req_headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            body = json.loads(resp.read().decode("utf-8"))
            return resp.status, body, resp.headers
    except urllib.error.HTTPError as err:
        body = json.loads(err.read().decode("utf-8"))
        return err.code, body, err.headers


def test_dashboard_health_overview_and_security_headers(tmp_path: Path) -> None:
    srv, thread = _start_isolated_dashboard(tmp_path)
    base = f"http://127.0.0.1:{srv.server_port}"
    try:
        # 1. HTML 响应安全头 (_send_html)
        with urllib.request.urlopen(base + "/", timeout=5) as r_html:
            assert r_html.status == 200
            _assert_security_headers(r_html.headers)
            assert "PrismQuant" in r_html.read().decode("utf-8")

        # 2. SVG 响应安全头 (_send_svg)
        with urllib.request.urlopen(base + "/logo.svg", timeout=5) as r_svg:
            assert r_svg.status == 200
            _assert_security_headers(r_svg.headers)
            assert "<svg" in r_svg.read().decode("utf-8")

        # 3. GET /api/health (_send_json)
        with urllib.request.urlopen(base + "/api/health", timeout=5) as r_health:
            assert r_health.status == 200
            _assert_security_headers(r_health.headers)
            health = json.loads(r_health.read().decode("utf-8"))
            assert health == {
                "ok": True,
                "service": "PrismQuant",
                "kernels": ["PrismFlow-TradFi", "PrismPulse-Crypto"],
            }

        # 4. GET /api/kernels/overview
        with urllib.request.urlopen(base + "/api/kernels/overview", timeout=5) as r_ov:
            assert r_ov.status == 200
            _assert_security_headers(r_ov.headers)
            ov = json.loads(r_ov.read().decode("utf-8"))
            assert ov["ok"] is True
            assert ov["tradfi_kernel"]["name"] == "PrismFlow-TradFi"
            op_names = {op["name"] for op in ov["tradfi_kernel"]["operators"]}
            assert {"PitGate", "CSZScore", "CSRank", "KaufmanER", "WilderRSI"}.issubset(op_names)
            preset_ids = {m["manifest_id"] for m in ov["tradfi_kernel"]["preset_manifests"]}
            assert "prismflow_qvm_momentum" in preset_ids
            assert ov["pulse_kernel"]["name"] == "PrismPulse-Crypto"
            assert "MicrostructureReflexShield" in ov["pulse_kernel"]["components"]
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=2)


def test_tradfi_and_crypto_kernel_post_apis_and_token_auth(tmp_path: Path) -> None:
    srv, thread = _start_isolated_dashboard(tmp_path)
    port = srv.server_port
    base = f"http://127.0.0.1:{port}"
    try:
        # 1. 缺失安全令牌必须返回 403
        st_no_tok, body_no_tok, h_no_tok = _post_json(
            base + "/api/tradfi/kernel/evaluate",
            {},
            port=port,
        )
        assert st_no_tok == 403
        _assert_security_headers(h_no_tok)
        assert "error" in body_no_tok

        # 2. 使用新标准请求头 X-PrismQuant-Token 正常评估预设 TradFi Manifest
        st_ok, res_default, h_ok = _post_json(
            base + "/api/tradfi/kernel/evaluate",
            {"symbols": ["SPY", "QQQ", "IWM", "AAPL", "MSFT", "NVDA"]},
            port=port,
            headers={"X-PrismQuant-Token": srv.csrf_token},
        )
        assert st_ok == 200
        _assert_security_headers(h_ok)
        assert res_default["ok"] is True
        assert res_default["required_lookback"] >= 1
        assert res_default["dag_cache_hits"] >= 0
        assert set(res_default["symbols"]) == {"AAPL", "IWM", "MSFT", "NVDA", "QQQ", "SPY"}
        weights_vals = list(res_default["target_weights"].values())
        assert 0.0 < sum(weights_vals) <= 1.0 + 1e-6
        assert all(0.0 <= w <= 0.30 + 1e-6 for w in weights_vals)

        # 3. 自定义多公式求值（包含共享子表达式以验证 DAG 缓存命中）
        st_custom, res_custom, _ = _post_json(
            base + "/api/tradfi/kernel/evaluate",
            {
                "formulas": [
                    {"formula": "PitGate(CSZScore(Ret($close, 5)), lag_bars=1)", "weight": 0.6},
                    {"formula": "PitGate(CSZScore(Ret($close, 5)), lag_bars=1) * 0.5 + PitGate(CSRank(KaufmanER($close, 10)), lag_bars=1)", "weight": 0.4},
                ],
                "symbols": ["SPY", "QQQ", "IWM", "AAPL"],
            },
            port=port,
            headers={"X-PrismQuant-Token": srv.csrf_token},
        )
        assert st_custom == 200
        assert res_custom["ok"] is True
        assert res_custom["dag_cache_hits"] >= 1

        # 4. 非法 AST 公式必须返回 400 JSON 错误（绝不 500 崩溃）
        for bad_formula in (
            "__import__('os').system('echo hacked')",
            "UnknownMagicOp($close, 5)",
            "",
        ):
            st_bad, body_bad, h_bad = _post_json(
                base + "/api/tradfi/kernel/evaluate",
                {"formulas": [bad_formula]},
                port=port,
                headers={"X-PrismQuant-Token": srv.csrf_token},
            )
            assert st_bad == 400
            _assert_security_headers(h_bad)
            assert body_bad["ok"] is False
            assert "error" in body_bad

        # 5. 向后兼容 X-AIQ-Token + POST /api/crypto/kernel/telemetry（默认微结构快照）
        st_crypto, res_crypto, h_crypto = _post_json(
            base + "/api/crypto/kernel/telemetry",
            {"symbol": "BTCUSDT", "ker_15m": 0.38, "annualized_funding_pct": 14.0},
            port=port,
            headers={"X-AIQ-Token": srv.csrf_token},
        )
        assert st_crypto == 200
        _assert_security_headers(h_crypto)
        assert res_crypto["ok"] is True
        assert res_crypto["symbol"] == "BTCUSDT"
        assert "ofi_zscore" in res_crypto
        assert 0.0 <= res_crypto["vpin_toxicity"] <= 1.0
        assert res_crypto["hawkes_intensity"] > 0.0
        assert isinstance(res_crypto["shield_active"], bool)
        alloc = res_crypto["allocation"]
        assert pytest.approx(
            alloc["directional_budget_pct"] + alloc["funding_carry_budget_pct"] + alloc["cash_reserve_pct"],
            abs=1e-3,
        ) == 100.0

        # 6. 注入极端宽点差盘口与单边买盘冲击，触发微结构护盾并收紧方向性预算
        st_shock, res_shock, _ = _post_json(
            base + "/api/crypto/kernel/telemetry",
            {
                "symbol": "ETHUSDT",
                "ker_15m": 0.45,
                "annualized_funding_pct": 10.0,
                "book_snapshots": [
                    {"timestamp_ms": 1000, "bid_px": 3000.0, "bid_sz": 5.0, "ask_px": 3000.5, "ask_sz": 5.0},
                    {"timestamp_ms": 1200, "bid_px": 2990.0, "bid_sz": 1.0, "ask_px": 3010.0, "ask_sz": 1.0},
                ],
                "trades": [
                    {"timestamp_ms": 1250 + i * 20, "price": 3005.0, "size": 25.0, "side": "BUY"}
                    for i in range(6)
                ],
            },
            port=port,
            headers={"X-PrismQuant-Token": srv.csrf_token},
        )
        assert st_shock == 200
        assert res_shock["shield_active"] is True
        assert res_shock["execution_tactic"] == "WIDEN_QUOTES_SHIELD"
        assert res_shock["directional_budget_pct"] <= 10.0

        # 7. POST /api/tradfi/kernel/evolve：符号因子遗传进化与 DSR 门禁
        st_evo, res_evo, h_evo = _post_json(
            base + "/api/tradfi/kernel/evolve",
            {"generations": 2, "population_size": 8},
            port=port,
            headers={"X-PrismQuant-Token": srv.csrf_token},
        )
        assert st_evo == 200
        _assert_security_headers(h_evo)
        assert res_evo["ok"] is True
        evo = res_evo["evolution"]
        assert evo["generations"] == 2
        assert evo["population_size"] == 8
        assert evo["total_trials"] >= 8
        assert isinstance(evo["candidates"], list) and len(evo["candidates"]) >= 1
        top_cand = evo["candidates"][0]
        assert top_cand["formula"] == evo["top_formula"]
        assert "oos_mean_ic" in top_cand and "oos_ic_tstat" in top_cand and "deflated_sharpe_prob" in top_cand
        assert 0.0 <= evo["deflated_sharpe_prob"] <= 1.0
        rec_weights = evo["recommended_weights"]
        assert isinstance(rec_weights, dict) and len(rec_weights) >= 2
        assert 0.0 <= sum(rec_weights.values()) <= 1.0 + 1e-6

        st_evo_bad, body_evo_bad, _ = _post_json(
            base + "/api/tradfi/kernel/evolve",
            {"generations": 0},
            port=port,
            headers={"X-PrismQuant-Token": srv.csrf_token},
        )
        assert st_evo_bad == 400
        assert body_evo_bad["ok"] is False

        # 8. POST /api/crypto/kernel/arb-scan：三所跨市场套利扫描与 Almgren-Chriss 拆单
        st_arb, res_arb, h_arb = _post_json(
            base + "/api/crypto/kernel/arb-scan",
            {"notional_usd": 6500.0, "symbol": "ETHUSDT"},
            port=port,
            headers={"X-PrismQuant-Token": srv.csrf_token},
        )
        assert st_arb == 200
        _assert_security_headers(h_arb)
        assert res_arb["ok"] is True
        arb = res_arb["arb"]
        assert arb["data_source"] == "synthetic_fallback"
        assert arb["opportunity_count"] >= 6
        assert len(arb["opportunities"]) == arb["opportunity_count"]
        best_opp = arb["best_opportunity"]
        assert best_opp["long_venue"] != best_opp["short_venue"]
        assert "net_apr_pct" in best_opp and "breakeven_hours" in best_opp

        exec_plan = res_arb["execution_plan"]
        assert exec_plan["symbol"] == "ETHUSDT"
        assert pytest.approx(exec_plan["total_notional_usd"], rel=1e-6) == 6500.0
        assert exec_plan["micro_price"] > 0.0
        assert exec_plan["saved_impact_bps"] >= 0.0
        assert len(exec_plan["slices"]) == exec_plan["n_slices"] >= 2
        assert pytest.approx(sum(s["notional_usd"] for s in exec_plan["slices"]), abs=1e-4) == 6500.0

        st_arb_bad, body_arb_bad, _ = _post_json(
            base + "/api/crypto/kernel/arb-scan",
            {"notional_usd": -100.0},
            port=port,
            headers={"X-PrismQuant-Token": srv.csrf_token},
        )
        assert st_arb_bad == 400
        assert body_arb_bad["ok"] is False
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=2)


def test_cli_kernel_bench_json_and_text(capsys) -> None:
    rc_json = cli_main(["kernel-bench", "--json"])
    assert rc_json == 0
    out_json = capsys.readouterr().out
    payload = json.loads(out_json)
    assert payload["ok"] is True
    assert payload["total_elapsed_ms"] >= 0.0
    assert payload["tradfi_kernel"]["name"] == "PrismFlow-TradFi"
    assert payload["tradfi_kernel"]["dag_cache_hits"] >= 1
    assert payload["pulse_kernel"]["name"] == "PrismPulse-Crypto"
    assert payload["pulse_kernel"]["steady_shield_active"] is False
    assert payload["pulse_kernel"]["shock_shield_active"] is True
    assert payload["pulse_kernel"]["queue_fill_ratio"] > 0.0

    rc_txt = cli_main(["kernel-bench"])
    assert rc_txt == 0
    out_txt = capsys.readouterr().out
    assert "PrismFlow-TradFi" in out_txt
    assert "PrismPulse-Crypto" in out_txt


def test_commercial_release_suite_and_pyproject_metadata() -> None:
    pyproject_data = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    proj = pyproject_data["project"]
    assert proj["name"] == "prismquant-os"
    assert proj["version"]
    assert proj["license"] == "Apache-2.0"
    assert "LICENSE" in proj.get("license-files", [])
    assert len(proj["keywords"]) >= 5
    assert not any(c.startswith("License ::") for c in proj["classifiers"])
    assert proj["scripts"]["pquant"] == "quant_system.__main__:main"
    assert proj["scripts"]["prismquant"] == "quant_system.__main__:main"

    required_files = [
        "LICENSE",
        "SECURITY.md",
        "CONTRIBUTING.md",
        "ARCHITECTURE.md",
        "README.md",
        "README_ZH_CN.md",
        "Dockerfile",
        "docker-compose.yml",
        ".github/workflows/ci.yml",
    ]
    for rel in required_files:
        p = REPO_ROOT / rel
        assert p.is_file(), f"缺少商业化发布文件: {rel}"
        assert p.stat().st_size > 100, f"商业化发布文件内容过短: {rel}"

    assert "Apache License" in (REPO_ROOT / "LICENSE").read_text(encoding="utf-8")
    assert "8770" in (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "services:" in (REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert "pytest" in (REPO_ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")

    pkg_data = pyproject_data.get("tool", {}).get("setuptools", {}).get("package-data", {})
    assert pkg_data, "pyproject.toml 缺少 [tool.setuptools.package-data]"
    assert any("dashboard/*.html" in patterns for patterns in pkg_data.values())


def test_alpha_x_cycle_integrates_pulse_kernel_and_widens_maker(tmp_path: Path) -> None:
    """用 mock adapter 验证 run_alpha_x_cycle 贯通 PrismPulse 护盾、预算编排与实盘级 Maker 退让保护。"""
    from datetime import datetime, timedelta, timezone
    from quant_system.data.bars import Bar
    from quant_system.prism_core.alpha_x import crypto_runner
    from quant_system.prism_core.exchanges.base import ExchangeProfile, OrderBookImbalance

    def _make_bars(symbol: str, *, n: int, start: float, step: float, minutes: int) -> list[Bar]:
        t0 = datetime(2026, 11, 20, 0, 0, tzinfo=timezone.utc)
        out: list[Bar] = []
        for idx in range(n):
            c = round(start + idx * step, 4)
            out.append(
                Bar(
                    symbol=symbol,
                    timestamp=t0 + timedelta(minutes=idx * minutes),
                    open=round(c - step * 0.4, 4),
                    high=round(c + abs(step) * 0.6 + 0.15, 4),
                    low=round(c - abs(step) * 0.5 - 0.1, 4),
                    close=c,
                    volume=1200.0 + idx * 10.0,
                )
            )
        return out

    class _MockAdapter:
        def __init__(self, *, spread_bps: float) -> None:
            self.spread_bps = float(spread_bps)
            self.profile = ExchangeProfile(
                venue_id="binance",
                display_name="Binance Futures",
                display_name_zh="币安合约",
                domain="crypto",
                perp_api_label="FAPI",
                supports_perpetuals=True,
                supports_tradfi_perps=True,
                supports_options=True,
                supports_alpha_pool=True,
                supports_funding_arb=True,
                maker_fee_bps=2.0,
                taker_fee_bps=5.0,
            )
            self._b15 = _make_bars("SOLUSDT", n=64, start=150.0, step=0.4, minutes=15)
            prev = self._b15[-1]
            self._b15[-1] = Bar(
                symbol="SOLUSDT",
                timestamp=prev.timestamp,
                open=prev.open,
                high=round(prev.close + 2.5, 4),
                low=round(prev.close - 0.1, 4),
                close=round(prev.close + 2.2, 4),
                volume=4200.0,
            )
            self._b1h = _make_bars("SOLUSDT", n=64, start=140.0, step=0.9, minutes=60)
            self._b4h = _make_bars("SOLUSDT", n=48, start=130.0, step=1.5, minutes=240)
            self._mark = float(self._b15[-1].close)

        def has_credentials(self) -> bool:
            return False

        def exchange_info(self) -> dict:
            return {"symbols": {"SOLUSDT": {"min_notional": 5.0}}}

        def premium_index(self, symbol: str | None = None) -> dict:
            return {
                "SOLUSDT": {
                    "mark_price": self._mark,
                    "last_funding_pct": 0.015,
                    "annualized_funding_pct": 16.425,
                }
            }

        def ticker_24hr(self, symbol: str | None = None) -> dict:
            return {"SOLUSDT": {"last_price": self._mark, "quote_volume_usd": 450_000_000.0}}

        def open_interest_change(self, symbol: str, *, period: str = "15m", limit: int = 8) -> dict:
            return {"oi_change_pct": 1.2}

        def taker_long_short_ratio(self, symbol: str, *, period: str = "15m", limit: int = 4) -> dict:
            return {"window_ratio": 1.22}

        def orderbook_imbalance(self, symbol: str, *, depth: int = 20) -> OrderBookImbalance:
            half = self._mark * self.spread_bps / 20_000.0
            return OrderBookImbalance(
                symbol=symbol,
                best_bid=round(self._mark - half, 6),
                best_ask=round(self._mark + half, 6),
                spread_bps=self.spread_bps,
                bid_notional_top10=120_000.0,
                ask_notional_top10=80_000.0,
                imbalance_ratio=0.2,
            )

        def klines(self, symbol: str, *, interval: str = "1h", limit: int = 120, closed_only: bool = True) -> list[Bar]:
            if interval == "15m":
                return self._b15[-limit:]
            if interval == "1h":
                return self._b1h[-limit:]
            return self._b4h[-limit:]

        def options_iv_summary(self, underlying: str = "BTCUSDT"):
            return None

        def alpha_hot_tokens(self, limit: int = 15):
            return []

    crypto_runner._PULSE_SHIELDS.pop("binance", None)
    try:
        # 1) 稳态盘口：生成 pulse_kernel 遥测与预算计划
        res_calm = crypto_runner.run_alpha_x_cycle(
            venue_id="binance",
            symbols=["SOLUSDT"],
            capital_usd=200.0,
            risk_profile="micro_challenge",
            runtime_config_path=tmp_path / "user_config.json",
            kill_switch_path=tmp_path / "KILL_SWITCH",
            adapter=_MockAdapter(spread_bps=2.5),
            state_path=tmp_path / "alpha_calm.json",
            attribution_path=tmp_path / "attr_calm.json",
            now=datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc),
        )
        assert res_calm["ok"] is True
        pk_calm = res_calm["state"]["pulse_kernel"]
        assert isinstance(pk_calm["shield_active_symbols"], list)
        assert pk_calm["shield_active_symbols"] == []
        assert 0.0 <= pk_calm["max_vpin_toxicity"] <= 1.0
        assert pk_calm["max_hawkes_intensity"] > 0.0
        lead_calm = pk_calm["lead_plan"]
        assert "directional_budget_pct" in lead_calm
        assert "funding_carry_budget_pct" in lead_calm
        assert lead_calm["execution_tactic"] in {"MAKER_POST_ONLY", "CARRY_HARVEST", "WIDEN_QUOTES_SHIELD", "DEFENSIVE_FLAT"}

        # 2) 宽点差冲击盘口 (18 bps >= 15 bps 且 <= 22 bps 路由门限)：触发护盾并动态加宽 LONG maker_limit_price
        res_shock = crypto_runner.run_alpha_x_cycle(
            venue_id="binance",
            symbols=["SOLUSDT"],
            capital_usd=200.0,
            risk_profile="micro_challenge",
            runtime_config_path=tmp_path / "user_config.json",
            kill_switch_path=tmp_path / "KILL_SWITCH",
            adapter=_MockAdapter(spread_bps=18.0),
            state_path=tmp_path / "alpha_shock.json",
            attribution_path=tmp_path / "attr_shock.json",
            now=datetime(2026, 11, 28, 12, 1, tzinfo=timezone.utc),
        )
        pk_shock = res_shock["state"]["pulse_kernel"]
        assert "SOLUSDT" in pk_shock["shield_active_symbols"]
        assert pk_shock["lead_plan"]["execution_tactic"] == "WIDEN_QUOTES_SHIELD"
        assert pk_shock["lead_plan"]["maker_offset_bps"] > 3.0
        sig_shock = res_shock["state"]["last_signals"][0]
        assert sig_shock["action"] == "LONG"
        assert sig_shock["maker_limit_price"] < sig_shock["entry_price"] * (1.0 - 0.0003)
        assert sig_shock["maker_limit_price"] > sig_shock["stop_price"]
    finally:
        crypto_runner._PULSE_SHIELDS.pop("binance", None)
