"""PrismQuant 品牌入口、CLI 交互操作台、看板侧滑设置 API 与 DNS Rebinding 防护测试。"""

from __future__ import annotations

import http.client
import json
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

import prismquant
from quant_system.__main__ import main as cli_main
from quant_system.cli_console import (
    apply_settings_update,
    build_settings_snapshot,
    run_cli_console,
)
from quant_system.dashboard.server import create_server, is_valid_host
from quant_system.runtime_config import load_runtime_config


def test_prismquant_brand_and_host_validator():
    assert prismquant.__brand__ == "PrismQuant"
    assert prismquant.__version__ == "0.9.0-preview"
    assert prismquant.__version_display__ == "V0.9.0 Preview"
    assert is_valid_host("127.0.0.1:8770", 8770) is True
    assert is_valid_host("localhost:8770", 8770) is True
    assert is_valid_host("127.0.0.1", 8770) is True
    assert is_valid_host("evil.com:8770", 8770) is False
    assert is_valid_host("127.0.0.1.evil.com:8770", 8770) is False
    assert is_valid_host("", 8770) is False


def test_cli_console_interactive_flow_and_secret_masking(tmp_path: Path, monkeypatch):
    cfg_path = tmp_path / "user_config.json"
    sec_path = tmp_path / "secrets.dpapi.json"
    kill_path = tmp_path / "KILL_SWITCH"
    for env_k in ("OPENAI_API_KEY", "BINANCE_API_KEY", "BINANCE_API_SECRET", "DEEPSEEK_API_KEY"):
        monkeypatch.delenv(env_k, raising=False)

    # 开发者 REPL 命令流：
    # 切换模型至 openai + 预算 25 + 录入 DPAPI 密钥 -> 切换渠道 binance + 录入密钥
    # 切换策略 alpha_stock_swing + 修改标的池 -> 激活急停 -> 解除急停 -> 退出
    scripted_inputs = iter([
        "llm use openai",
        "params set llm_cost_cap_usd 25",
        "secret set openai_api_key sk-proj-supersecret9876",
        "venue use binance",
        "secret set binance_api_key bnc-key-11223344",
        "secret set binance_api_secret bnc-sec-55667788",
        "strategy use alpha_stock_swing",
        "universe reset",
        "kill",
        "resume",
        "exit",
    ])
    outputs: list[str] = []
    rc = run_cli_console(
        config_path=cfg_path,
        secrets_path=sec_path,
        kill_switch_path=kill_path,
        input_fn=lambda _p: next(scripted_inputs),
        print_fn=outputs.append,
    )
    assert rc == 0
    assert not kill_path.exists()

    saved = load_runtime_config(cfg_path)
    assert saved.llm_provider == "openai"
    assert saved.llm_model == "gpt-6-luna"
    assert saved.llm_cost_cap_usd == 25.0
    assert saved.venue == "binance"
    assert saved.market_track == "crypto_spot"
    assert saved.strategy_mode == "alpha_stock_swing"

    snap = build_settings_snapshot(config_path=cfg_path, secrets_path=sec_path)
    raw_dump = json.dumps(snap, ensure_ascii=False)
    # 严禁任何明文密钥泄露在快照中
    assert "sk-proj-supersecret9876" not in raw_dump
    assert "bnc-key-11223344" not in raw_dump
    assert "bnc-sec-55667788" not in raw_dump
    assert snap["llm_presets"]["openai"]["key_status"]["configured"] is True
    assert snap["llm_presets"]["openai"]["key_status"]["masked"].endswith("9876")
    assert snap["venue_presets"]["binance"]["credentials_configured"] is True

    # 测试清除密钥
    snap_cleared = apply_settings_update(
        {"clear_secrets": ["openai_api_key"]},
        config_path=cfg_path,
        secrets_path=sec_path,
    )
    assert snap_cleared["llm_presets"]["openai"]["key_status"]["configured"] is False


def test_dashboard_settings_endpoints_logo_and_dns_rebinding_guard(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    cfg_path = tmp_path / "user_config.json"
    sec_path = tmp_path / "secrets.dpapi.json"

    def _fake_llm_tester(cfg, *, api_key_override=None):
        return {
            "ok": True,
            "provider": cfg.llm_provider,
            "model": cfg.resolved_llm_model(),
            "used_override": bool(api_key_override),
            "message": f"{cfg.llm_provider} 连通正常 (18ms)",
        }

    def _fake_venue_tester(venue_id, cfg, **kwargs):
        return {
            "ok": True,
            "venue": venue_id,
            "market_track": cfg.market_track,
            "has_temp_key": bool(kwargs.get("api_key")),
            "message": f"{venue_id.upper()} 现货行情连通正常 (22ms)",
        }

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
        runtime_config_path=cfg_path,
        secrets_path=sec_path,
        llm_tester=_fake_llm_tester,
        venue_tester=_fake_venue_tester,
    )
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    port = srv.server_port
    base = f"http://127.0.0.1:{port}"
    try:
        # 1. 首页品牌、V0.9.0 Preview 版本、双模式切换与操作台抽屉存在
        index_html = urllib.request.urlopen(base + "/").read().decode("utf-8")
        assert "PrismQuant" in index_html
        assert "V0.9.0 Preview" in index_html
        assert "操作台设置" in index_html
        assert "btnModeBeginner" in index_html and "btnModeDev" in index_html
        assert "settingsDrawer" in index_html

        # 2. 独立瑞士几何矢量图标 /logo.svg 正常返回极简 3 折面 SVG（无六边形/虚线杂音）
        with urllib.request.urlopen(base + "/logo.svg") as r_logo:
            assert r_logo.status == 200
            assert "image/svg+xml" in (r_logo.headers.get("Content-Type") or "")
            svg_txt = r_logo.read().decode("utf-8")
            assert "<svg" in svg_txt and "<path" in svg_txt
            assert "stroke-dasharray" not in svg_txt and "<polygon" not in svg_txt

        # 3. DNS Rebinding 防护：伪造 Host: evil.com 必须返回 403
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            conn.request("GET", "/api/settings", headers={"Host": f"evil.com:{port}"})
            r_evil = conn.getresponse()
            r_evil.read()
            assert r_evil.status == 403
        finally:
            conn.close()

        conn2 = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            conn2.request(
                "POST",
                "/api/settings",
                body=b'{"config":{"venue":"okx"}}',
                headers={
                    "Host": f"evil.com:{port}",
                    "Origin": base,
                    "X-AIQ-Token": srv.csrf_token,
                    "Content-Type": "application/json",
                },
            )
            r_evil_post = conn2.getresponse()
            r_evil_post.read()
            assert r_evil_post.status == 403
        finally:
            conn2.close()

        # 4. CSRF 拦截未授权 POST /api/settings
        bad_req = urllib.request.Request(
            base + "/api/settings",
            data=b'{"config":{"venue":"bybit"}}',
            headers={"Origin": base, "X-AIQ-Token": "wrong-token", "Content-Type": "application/json"},
            method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as err:
            urllib.request.urlopen(bad_req)
        assert err.value.code == 403

        # 5. 未初始化安全金库前：允许保存非交易 AI 密钥与渠道切换，但严禁保存交易所/券商实盘 API 凭据（403 VAULT_NOT_ENROLLED）
        blocked_venue_body = json.dumps({
            "config": {"venue": "okx"},
            "secrets": {
                "okx_api_key": "okx-k-9999",
                "okx_api_secret": "okx-s-8888",
                "okx_api_passphrase": "okx-p-7777",
            },
        }).encode("utf-8")
        blocked_req = urllib.request.Request(
            base + "/api/settings",
            data=blocked_venue_body,
            headers={"Origin": base, "X-AIQ-Token": srv.csrf_token, "Content-Type": "application/json"},
            method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as blocked_err:
            urllib.request.urlopen(blocked_req)
        assert blocked_err.value.code == 403
        blocked_payload = json.loads(blocked_err.value.read().decode("utf-8"))
        assert blocked_payload.get("code") == "VAULT_NOT_ENROLLED"

        # 5b. 初始化并解封安全金库后，允许合法 POST /api/settings 更新多厂商 LLM + 加密渠道 + 实盘密钥，且绝不回显明文
        from quant_system.security.totp_qr import compute_totp

        init_req = urllib.request.Request(
            base + "/api/security/enroll-init",
            data=b"{}",
            headers={"Origin": base, "X-AIQ-Token": srv.csrf_token, "Content-Type": "application/json"},
            method="POST",
        )
        init_data = json.loads(urllib.request.urlopen(init_req).read().decode("utf-8"))
        enroll_req = urllib.request.Request(
            base + "/api/security/enroll-confirm",
            data=json.dumps({
                "master_password": "VaultPass2026!Secure",
                "security_qa": [
                    {"question": "你的第一只股票代码？", "answer": "英伟达"},
                    {"question": "你的冷钱包暗语？", "answer": "星辰大海"},
                ],
                "totp_code": compute_totp(init_data["totp_secret"]),
                "ack_saved_key": True,
            }).encode("utf-8"),
            headers={"Origin": base, "X-AIQ-Token": srv.csrf_token, "Content-Type": "application/json"},
            method="POST",
        )
        enroll_res = json.loads(urllib.request.urlopen(enroll_req).read().decode("utf-8"))
        assert enroll_res["ok"] is True

        update_body = json.dumps({
            "config": {
                "llm_provider": "openrouter",
                "llm_model": "anthropic/claude-fable-5.2",
                "llm_cost_cap_usd": 18.5,
                "venue": "okx",
                "crypto_universe": ["BTCUSDT", "ETHUSDT"],
            },
            "secrets": {
                "openrouter_api_key": "sk-or-v1-topsecret4321",
                "okx_api_key": "okx-k-9999",
                "okx_api_secret": "okx-s-8888",
                "okx_api_passphrase": "okx-p-7777",
            },
        }).encode("utf-8")
        ok_req = urllib.request.Request(
            base + "/api/settings",
            data=update_body,
            headers={"Origin": base, "X-AIQ-Token": srv.csrf_token, "Content-Type": "application/json"},
            method="POST",
        )
        res_save = json.loads(urllib.request.urlopen(ok_req).read().decode("utf-8"))
        assert res_save["ok"] is True
        raw_settings_str = json.dumps(res_save)
        assert "sk-or-v1-topsecret4321" not in raw_settings_str
        assert "okx-s-8888" not in raw_settings_str
        assert res_save["settings"]["config"]["venue"] == "okx"
        assert res_save["settings"]["config"]["market_track"] == "crypto_spot"
        assert res_save["settings"]["llm_presets"]["openrouter"]["key_status"]["masked"].endswith("4321")

        # /api/status 中的 system 字段同步反映新渠道与新模型
        st_payload = json.loads(urllib.request.urlopen(base + "/api/status").read().decode("utf-8"))
        assert st_payload["system"]["brand_name"] == "PrismQuant"
        assert st_payload["system"]["venue"] == "okx"
        assert st_payload["system"]["market_track"] == "crypto_spot"
        assert st_payload["system"]["llm_provider"] == "openrouter"
        assert st_payload["system"]["llm_configured"] is True

        # 6. POST /api/test-llm 与 /api/test-venue 探针接口
        probe_llm_req = urllib.request.Request(
            base + "/api/test-llm",
            data=json.dumps({"config": {"llm_provider": "ollama"}, "api_key": ""}).encode("utf-8"),
            headers={"Origin": base, "X-AIQ-Token": srv.csrf_token, "Content-Type": "application/json"},
            method="POST",
        )
        probe_llm = json.loads(urllib.request.urlopen(probe_llm_req).read().decode("utf-8"))
        assert probe_llm["ok"] is True
        assert probe_llm["provider"] == "ollama"

        probe_venue_req = urllib.request.Request(
            base + "/api/test-venue",
            data=json.dumps({"venue": "bybit", "secrets": {"bybit_api_key": "temp-k"}}).encode("utf-8"),
            headers={"Origin": base, "X-AIQ-Token": srv.csrf_token, "Content-Type": "application/json"},
            method="POST",
        )
        probe_venue = json.loads(urllib.request.urlopen(probe_venue_req).read().decode("utf-8"))
        assert probe_venue["ok"] is True
        assert probe_venue["venue"] == "bybit"
        assert probe_venue["has_temp_key"] is True
    finally:
        srv.shutdown()
        srv.server_close()


def test_cli_paper_fake_data_accepts_venue_flag():
    rc = cli_main(["paper", "--once", "--fake-data", "--venue", "binance"])
    assert rc == 0


def test_adversarial_audit_phase4_regressions(tmp_path: Path):
    """覆盖第四阶段对抗审查揪出的全部边界问题（LLM 关闭零调用、低于 $1 加密货币精度、24h 日 K 闭合、live 禁用 paper_only）。"""
    from datetime import datetime, timezone
    from quant_system.__main__ import check_live_gate
    from quant_system.broker.base import Position, Quote
    from quant_system.config import Settings, settings_for_strategy
    from quant_system.data.bars import Bar, filter_closed_daily_bars
    from quant_system.llm.risk_filter import LLMRiskFilter
    from quant_system.risk.gate import Approved, OrderIntent, RiskState, check_order

    # 1. llm_enabled=False 时 needs_refresh 永不触发网络请求，且 light_for 返回 green
    now = datetime(2026, 11, 25, 15, 0, tzinfo=timezone.utc)
    rf = LLMRiskFilter(
        headline_fetcher=lambda _s: (_ for _ in ()).throw(AssertionError("should not fetch")),
        enabled=False,
    )
    assert rf.needs_refresh(now) is False
    assert rf.refresh(["BTCUSDT"], now) == {}
    assert rf.light_for("BTCUSDT", now) == "green"

    # 2. 低于 $1 的加密货币（DOGEUSDT $0.1462 / PEPE $0.000012）买入与紧急止损卖出均不因 2 位小数舍入被误拒
    crypto_cfg = Settings(
        mode="paper",
        capital_usd=10_000.0,
        max_order_notional_usd=10_000.0,
        universe=("DOGEUSDT",),
        allow_extended_hours_orders=True,
        allow_fractional=True,
        qty_decimals=6,
        max_spread_bps=60.0,
        llm_required=False,
    )
    doge_q = Quote("DOGEUSDT", 0.1461, 0.1463, 0.1462, now)
    buy_res = check_order(
        OrderIntent(symbol="DOGEUSDT", side="BUY", quote=doge_q, desired_notional=500.0, reason="test"),
        RiskState(
            now=now,
            kill_switch_active=False,
            cash=10_000.0,
            positions={},
            open_orders=[],
            orders_today=0,
            daily_pnl=0.0,
            llm_fresh=True,
            llm_lights={"DOGEUSDT": "green"},
        ),
        crypto_cfg,
    )
    assert isinstance(buy_res, Approved)
    assert abs(buy_res.limit_price - 0.1464) < 1e-3

    sell_res = check_order(
        OrderIntent(symbol="DOGEUSDT", side="SELL", quote=doge_q, sell_quantity=1000.0, reason="hard_stop"),
        RiskState(
            now=now,
            kill_switch_active=False,
            cash=5_000.0,
            positions={"DOGEUSDT": Position("DOGEUSDT", 1000.0, 0.16, 146.2)},
            open_orders=[],
            orders_today=1,
            daily_pnl=-13.8,
            llm_fresh=False,
            llm_lights={"DOGEUSDT": "red"},
        ),
        crypto_cfg,
    )
    assert isinstance(sell_res, Approved)

    # 3. 7×24 加密日线过滤：00:00 UTC 开盘但当前仅 15:00 UTC（未满 24h）的当日 K 线必须被剔除
    b_prev = Bar("BTCUSDT", datetime(2026, 11, 24, 0, 0, tzinfo=timezone.utc), 90000, 92000, 89000, 91000, 1000)
    b_unclosed = Bar("BTCUSDT", datetime(2026, 11, 25, 0, 0, tzinfo=timezone.utc), 91000, 91500, 90500, 91200, 300)
    closed_crypto = filter_closed_daily_bars([b_prev, b_unclosed], now, is_crypto=True)
    assert len(closed_crypto) == 1
    assert closed_crypto[0].close == 91000

    # 4. check_live_gate 严禁 paper_only=True 的策略进入实盘
    ok_live, msg_live = check_live_gate(settings=settings_for_strategy("alpha_stock_swing", mode="live"))
    assert ok_live is False
    assert "模拟盘" in msg_live

    # 5. 切换渠道时自动清空残留 venue_base_url，不污染 IBKR 网关地址
    cfg_p = tmp_path / "u.json"
    sec_p = tmp_path / "s.json"
    apply_settings_update(
        {"config": {"venue": "binance", "venue_base_url": "https://api1.binance.com"}},
        config_path=cfg_p,
        secrets_path=sec_p,
    )
    snap_ibkr = apply_settings_update(
        {"config": {"venue": "ibkr"}},
        config_path=cfg_p,
        secrets_path=sec_p,
    )
    assert snap_ibkr["config"]["venue_base_url"] == ""
