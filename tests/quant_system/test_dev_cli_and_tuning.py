"""PrismQuant V0.9.0 Preview 开发者量化 REPL 操作台、参数热调、策略库与引导教程全覆盖测试。"""

from __future__ import annotations

import json
import threading
import urllib.request
from pathlib import Path

from quant_system.cli.console import (
    QuantDeveloperConsole,
    run_cli_console,
)
from quant_system.config import settings_for_strategy
from quant_system.dashboard.server import create_server
from quant_system.llm.provider_gateway import UnifiedLLMClient
from quant_system.onboarding_guides import LLM_ONBOARDING_GUIDES, VENUE_ONBOARDING_GUIDES
from quant_system.runtime_config import (
    DEVELOPER_PARAM_SPECS,
    LLM_PROVIDER_PRESETS,
    VENUE_PRESETS,
    UserRuntimeConfig,
    apply_developer_overrides_to_settings,
    build_alpha_params,
    load_runtime_config,
)


def test_onboarding_guides_cover_all_venues_and_llm_providers():
    for vid in VENUE_PRESETS:
        g = VENUE_ONBOARDING_GUIDES[vid]
        assert g["portal_url"].startswith("https://")
        assert len(g["steps"]) >= 4
        assert len(g["permissions_allow"]) >= 1
        assert len(g["permissions_deny"]) >= 1

    for pid in LLM_PROVIDER_PRESETS:
        g = LLM_ONBOARDING_GUIDES[pid]
        assert len(g["steps"]) >= 2
        assert g["cost_hint"]


def test_developer_repl_commands_tuning_strategy_universe_and_dual_mode(tmp_path: Path):
    cfg_p = tmp_path / "user_config.json"
    sec_p = tmp_path / "secrets.dpapi.json"
    kill_p = tmp_path / "KILL_SWITCH"
    st_p = tmp_path / "status.json"
    lg_p = tmp_path / "ledger.json"
    ld_p = tmp_path / "logs"

    st_p.write_text(
        json.dumps({
            "mode": "paper",
            "equity": 10520.5,
            "cash": 4200.0,
            "positions": {"NVDA": {"quantity": 30.0, "avg_price": 180.0, "market_value": 6320.5}},
            "signals": {"NVDA": {"regime": "BULL_OFFENSE", "action": "HOLD", "score": 88.2, "llm_light": "green", "reason": "趋势龙头"}},
        }),
        encoding="utf-8",
    )
    lg_p.write_text(json.dumps({"initial_capital": 10000.0, "cash": 4200.0, "fills": []}), encoding="utf-8")

    lines: list[str] = []
    console = QuantDeveloperConsole(
        config_path=cfg_p,
        secrets_path=sec_p,
        kill_switch_path=kill_p,
        status_path=st_p,
        paper_ledger_path=lg_p,
        logs_dir=ld_p,
        input_fn=lambda _p: "0",
        print_fn=lines.append,
        use_rich=False,
    )

    assert console.execute_line("help") == 0
    assert console.execute_line("status --json") == 0
    st_json = json.loads(lines[-1])
    assert st_json["version"] == "v0.35.0"
    assert st_json["status"]["equity"] == 10520.5

    assert console.execute_line("positions") == 0
    assert any("NVDA" in x for x in lines)

    assert console.execute_line("signals") == 0
    assert console.execute_line("strategy list") == 0
    assert console.execute_line("strategy info alpha_stock_swing") == 0
    assert console.execute_line("strategy use alpha_stock_swing") == 0

    # 开发者参数热调与非法范围拦截（已剔除实验流形参数 experimental_mode）
    assert console.execute_line("params show") == 0
    assert console.execute_line("params set calm_bull_vix_max 24") == 0
    assert console.execute_line("params set calm_bull_leverage 1.25") == 0
    assert console.execute_line("params set llm_temperature 0.35") == 0
    assert console.execute_line("params set max_positions 5") == 0
    assert console.execute_line("params set max_positions 999") == 1  # 超出安全范围必须拒收

    cfg = load_runtime_config(cfg_p)
    assert cfg.strategy_mode == "alpha_stock_swing"
    assert cfg.strategy_overrides["calm_bull_vix_max"] == 24.0
    assert cfg.strategy_overrides["calm_bull_leverage"] == 1.25
    assert cfg.llm_temperature == 0.35
    assert cfg.risk_overrides["max_positions"] == 5

    # 标的池增删与引导教程（CLI 默认英文，可实时切换 zh-CN / zh-TW / en）
    assert console.lang == "en"
    assert console.execute_line("universe add AAPL MSFT") == 0
    assert "AAPL" in load_runtime_config(cfg_p).us_custom_universe
    assert console.execute_line("guide binance") == 0
    assert any("Strictly Forbidden" in x for x in lines)
    assert console.execute_line("guide deepseek") == 0
    assert any("deepseek-flash" in x for x in lines)

    # 双模切换 (beginner <-> dev)
    assert console.execute_line("mode beginner") == 0
    assert load_runtime_config(cfg_p).ui_mode == "beginner"
    assert console.execute_line("mode dev") == 0
    assert load_runtime_config(cfg_p).ui_mode == "dev"

    # 重置开发者覆盖参数
    assert console.execute_line("params reset") == 0
    cfg_after = load_runtime_config(cfg_p)
    assert cfg_after.strategy_overrides == {}
    assert cfg_after.risk_overrides == {}

    # 非交互单次命令模式 (-c / exec_command)
    out_once: list[str] = []
    assert run_cli_console(
        config_path=cfg_p,
        secrets_path=sec_p,
        kill_switch_path=kill_p,
        print_fn=out_once.append,
        exec_command="params show --json",
    ) == 0
    parsed_params = json.loads(out_once[-1])
    assert len(parsed_params) == len(DEVELOPER_PARAM_SPECS)


def test_developer_overrides_propagate_to_paper_but_never_relax_live_hard_gates(tmp_path: Path):
    rt_cfg = UserRuntimeConfig(
        llm_provider="openai",
        llm_temperature=0.4,
        llm_max_tokens=512,
        llm_refresh_minutes=15,
        llm_max_age_minutes=45,
        strategy_mode="alpha_stock_swing",
        us_custom_universe=("NVDA", "AVGO", "TSM"),
        strategy_overrides={
            "calm_bull_vix_max": 24.0,
            "calm_bull_leverage": 1.20,
            "hard_stop_min_pct": 0.05,
        },
        risk_overrides={
            "max_positions": 5,
            "max_spread_bps": 65.0,
            "loop_seconds": 30,
        },
    )

    # 模拟盘：所有合法开发者参数均真实生效
    p_base = settings_for_strategy("alpha_stock_swing", capital_usd=10_000.0, mode="paper")
    p_eff = apply_developer_overrides_to_settings(p_base, rt_cfg)
    assert p_eff.max_positions == 5
    assert p_eff.max_spread_bps == 65.0
    assert p_eff.loop_seconds == 30
    assert p_eff.paper_max_gross_leverage == 1.20
    assert p_eff.universe == ("NVDA", "AVGO", "TSM")
    assert p_eff.llm_refresh_minutes == 15

    alpha_paper = build_alpha_params(p_eff.max_positions, rt_cfg.strategy_overrides, mode="paper")
    assert alpha_paper.experimental_mode == "off"
    assert alpha_paper.calm_bull_vix_max == 24.0
    assert alpha_paper.calm_bull_leverage == 1.20
    assert alpha_paper.hard_stop_min_pct == 0.05

    # 实盘：强制锁死，绝不放宽资金、杠杆、整股或标的池
    l_base = settings_for_strategy("core_index", mode="live")
    l_eff = apply_developer_overrides_to_settings(l_base, rt_cfg)
    assert l_eff.capital_usd == 100.0
    assert l_eff.allow_fractional is False
    assert l_eff.paper_max_gross_leverage == 1.0
    assert l_eff.max_positions == l_base.max_positions
    assert l_eff.universe == l_base.universe

    alpha_live = build_alpha_params(2, rt_cfg.strategy_overrides, mode="live")
    assert alpha_live.calm_bull_leverage == 1.0

    # UnifiedLLMClient 真实透传 temperature 与 max_tokens
    captured_payload: dict = {}

    def _fake_post(_url, _headers, body, _timeout):
        captured_payload.update(json.loads(body.decode("utf-8")))
        return {
            "choices": [{"message": {"content": '{"ok": true}'}}],
            "usage": {"prompt_tokens": 50, "completion_tokens": 10},
        }

    client = UnifiedLLMClient(
        rt_cfg,
        usage_path=tmp_path / "usage.json",
        lock_path=tmp_path / "usage.lock",
        key_provider=lambda: "sk-test",
        http_post=_fake_post,
    )
    client.complete_json("sys", "user")
    assert captured_payload["temperature"] == 0.4
    assert captured_payload["max_tokens"] == 512


def test_web_api_exposes_strategies_guides_and_persists_developer_overrides(tmp_path: Path):
    cfg_p = tmp_path / "user_config.json"
    sec_p = tmp_path / "secrets.dpapi.json"
    srv = create_server(
        "127.0.0.1",
        0,
        status_path=tmp_path / "status.json",
        paper_ledger_path=tmp_path / "paper.json",
        live_ledger_path=tmp_path / "live.json",
        validation_path=tmp_path / "val.json",
        kill_switch_path=tmp_path / "KILL_SWITCH",
        logs_dir=tmp_path / "logs",
        runtime_config_path=cfg_p,
        secrets_path=sec_p,
    )
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    base = f"http://127.0.0.1:{srv.server_port}"
    try:
        strats = json.loads(urllib.request.urlopen(base + "/api/strategies").read().decode("utf-8"))
        assert len(strats["strategies"]) >= 11

        snap = json.loads(urllib.request.urlopen(base + "/api/settings").read().decode("utf-8"))
        assert snap["version"] == "v0.35.0"
        assert "binance" in snap["venue_guides"]
        assert "deepseek" in snap["llm_guides"]
        assert "experimental_mode" not in snap["param_specs"]
        assert "calm_bull_vix_max" in snap["param_specs"]

        req = urllib.request.Request(
            base + "/api/settings",
            data=json.dumps({
                "config": {
                    "ui_mode": "beginner",
                    "llm_temperature": 0.25,
                    "strategy_overrides": {"score_power": 2.4},
                    "risk_overrides": {"loop_seconds": 45},
                }
            }).encode("utf-8"),
            headers={"Origin": base, "X-AIQ-Token": srv.csrf_token, "Content-Type": "application/json"},
            method="POST",
        )
        saved = json.loads(urllib.request.urlopen(req).read().decode("utf-8"))
        assert saved["ok"] is True
        assert saved["settings"]["config"]["ui_mode"] == "beginner"
        assert saved["settings"]["config"]["llm_temperature"] == 0.25
        assert saved["settings"]["config"]["strategy_overrides"]["score_power"] == 2.4
        assert saved["settings"]["config"]["risk_overrides"]["loop_seconds"] == 45
    finally:
        srv.shutdown()
        srv.server_close()


def test_xiaomi_squircle_logo_and_antigravity_fullpage_settings_ui():
    """验证小米超椭圆 Logo、去中文副标顶栏、零原生 <select>、8 大设置分区与三语切换控件。"""
    root = Path(__file__).resolve().parents[2]
    logo_svg = (root / "quant_system" / "dashboard" / "logo.svg").read_text(encoding="utf-8")
    assert "M16 1C27.75 1 31 4.25 31 16" in logo_svg
    assert "<path" in logo_svg
    assert "<polygon" not in logo_svg
    assert "stroke-dasharray" not in logo_svg

    from quant_system.dashboard import read_dashboard_bundle_text

    html = (root / "quant_system" / "dashboard" / "index.html").read_text(encoding="utf-8")
    bundle = read_dashboard_bundle_text()
    # 顶栏与标题不再残留中文副标
    assert "\u68f1\u955c\u91cf\u5316" not in html
    # 零原生 <select> DOM 元素（剔除注释后检查），全面使用自研 PQSelect
    import re
    html_no_comments = re.sub(r"<!--.*?-->|/\*.*?\*/", "", html, flags=re.S)
    assert not re.search(r"<select(?:\s+[^>]*>|\s*>)", html_no_comments, re.I)
    assert "pq-select" in bundle
    assert "pqSelectInit(" in bundle
    # 三语切换与全部 8 大 Antigravity 分栏设置面板
    for token in (
        "btnLangZhCn",
        "btnLangZhTw",
        "btnLangEn",
        "'zh-TW':",
        "en: {",
        "pane-general",
        "pane-venue",
        "pane-llm",
        "pane-strategy",
        "pane-crypto-ops",
        "pane-risk",
        "pane-alerts",
        "pane-engine",
        "M16 1C27.75 1 31 4.25 31 16",
    ):
        assert token in bundle, f"missing expected UI token: {token}"


def test_extended_developer_config_and_webhook_api(tmp_path: Path):
    """验证新增 35+ 开发者配置项夹紧落盘、模拟/实盘安全隔离、Webhook DPAPI 加密与 CSRF 探针。"""
    import urllib.error
    import pytest

    cfg_p = tmp_path / "user_config.json"
    sec_p = tmp_path / "secrets.dpapi.json"

    # 1. 参数校验与边界夹紧（含三语、轮询、时区、深度流形与执行细节）
    rt_cfg = UserRuntimeConfig(
        language="zh-TW",
        theme_pref="system",
        dashboard_poll_seconds=2,
        display_timezone="America/New_York",
        compact_tables=True,
        llm_timeout_seconds=180,  # 超过 90 上限应自动夹紧
        llm_news_lookback_hours=72,
        llm_json_fallback=False,
        benchmark_symbol="SPY",
        webhook_enabled=True,
        webhook_events=("fill", "stop_loss", "invalid_ev"),
        log_level="DEBUG",
        journal_retention_days=365,
        strategy_overrides={
            "sym_evo_min_t_stat": 2.1,
            "sym_evo_min_nursery_steps": 40,
            "wdro_radius_scale": 1.3,
            "hawkes_damping_strength": 1.4,
        },
        risk_overrides={
            "daily_loss_limit_pct": 0.05,
            "max_orders_per_day": 12,
            "max_quote_age_s": 30,
            "stale_order_cancel_cycles": 3,
            "order_tif": "gtc",
            "paper_fee_bps": 1.5,
            "paper_slippage_bps": 4.0,
        },
    )
    assert rt_cfg.language == "zh-TW"
    assert rt_cfg.theme_pref == "system"
    assert rt_cfg.dashboard_poll_seconds == 2
    assert rt_cfg.display_timezone == "America/New_York"
    assert rt_cfg.compact_tables is True
    assert rt_cfg.llm_timeout_seconds == 90  # clamped
    assert rt_cfg.benchmark_symbol == "SPY"
    assert rt_cfg.webhook_events == ("fill", "stop_loss")
    assert rt_cfg.log_level == "DEBUG"
    assert rt_cfg.journal_retention_days == 365

    # 2. paper 生效，live 绝对锁死
    p_eff = apply_developer_overrides_to_settings(
        settings_for_strategy("alpha_stock_swing", capital_usd=10_000.0, mode="paper"),
        rt_cfg,
    )
    assert p_eff.daily_loss_limit_usd == 500.0
    assert p_eff.max_orders_per_day == 12
    assert p_eff.max_quote_age_s == 30.0
    assert rt_cfg.risk_overrides["stale_order_cancel_cycles"] == 3
    assert rt_cfg.risk_overrides["order_tif"] == "gtc"

    l_base = settings_for_strategy("core_index", mode="live")
    l_eff = apply_developer_overrides_to_settings(l_base, rt_cfg)
    assert l_eff.daily_loss_limit_usd == l_base.daily_loss_limit_usd
    assert l_eff.max_orders_per_day == l_base.max_orders_per_day
    assert l_eff.capital_usd == 100.0

    # 3. Web API 加密保存 Webhook URL（绝不回显明文）+ POST /api/test-webhook + CSRF 鉴权
    probed_urls: list[str] = []

    def _fake_webhook_tester(url: str) -> dict:
        probed_urls.append(url)
        return {"ok": True, "message": "Webhook 连通正常（测试桩 HTTP 204）"}

    srv = create_server(
        "127.0.0.1",
        0,
        status_path=tmp_path / "status.json",
        paper_ledger_path=tmp_path / "paper.json",
        live_ledger_path=tmp_path / "live.json",
        validation_path=tmp_path / "val.json",
        kill_switch_path=tmp_path / "KILL_SWITCH",
        logs_dir=tmp_path / "logs",
        runtime_config_path=cfg_p,
        secrets_path=sec_p,
        webhook_tester=_fake_webhook_tester,
    )
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    base = f"http://127.0.0.1:{srv.server_port}"
    try:
        # 缺 CSRF Token 的 /api/test-webhook 必须 403
        bad_req = urllib.request.Request(
            base + "/api/test-webhook",
            data=b'{"webhook_url":"https://hooks.example.com/secret"}',
            headers={"Origin": base, "X-AIQ-Token": "bad", "Content-Type": "application/json"},
            method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as err:
            urllib.request.urlopen(bad_req)
        assert err.value.code == 403

        # 通过 /api/settings 保存新配置 + DPAPI 加密 Webhook URL
        secret_hook = "https://discord.com/api/webhooks/999999/super-secret-token-xyz"
        save_req = urllib.request.Request(
            base + "/api/settings",
            data=json.dumps({
                "config": {
                    "language": "en",
                    "dashboard_poll_seconds": 10,
                    "display_timezone": "UTC",
                    "compact_tables": True,
                    "webhook_enabled": True,
                    "webhook_events": ["fill", "crash"],
                    "log_level": "WARNING",
                    "journal_retention_days": 90,
                },
                "secrets": {"alert_webhook_url": secret_hook},
            }).encode("utf-8"),
            headers={"Origin": base, "X-AIQ-Token": srv.csrf_token, "Content-Type": "application/json"},
            method="POST",
        )
        saved = json.loads(urllib.request.urlopen(save_req).read().decode("utf-8"))
        assert saved["ok"] is True
        raw_json = json.dumps(saved)
        assert secret_hook not in raw_json
        assert "super-secret-token-xyz" not in raw_json
        assert saved["settings"]["webhook_status"]["configured"] is True
        assert saved["settings"]["config"]["language"] == "en"
        assert saved["settings"]["config"]["dashboard_poll_seconds"] == 10

        # /api/test-webhook 不传明文时自动读取本机 DPAPI 已存 Webhook URL
        test_req = urllib.request.Request(
            base + "/api/test-webhook",
            data=b"{}",
            headers={"Origin": base, "X-AIQ-Token": srv.csrf_token, "Content-Type": "application/json"},
            method="POST",
        )
        res = json.loads(urllib.request.urlopen(test_req).read().decode("utf-8"))
        assert res["ok"] is True
        assert probed_urls == [secret_hook]
    finally:
        srv.shutdown()
        srv.server_close()


def test_full_trilingual_i18n_zero_leakage():
    """全面验证 zh-CN / zh-TW / en 三语引擎零遗漏：静态节点、字典、引导、渲染函数与简转繁无残留。"""
    import re
    import subprocess
    import tempfile

    from quant_system.dashboard import read_dashboard_js_text

    root = Path(__file__).resolve().parents[2]
    html = (root / "quant_system" / "dashboard" / "index.html").read_text(encoding="utf-8")

    # 1. 静态 HTML body（去掉注释/样式/脚本及带 data-i18n 的元素、语言切换简/繁按钮）不应残留未标记的静态中文或中文 placeholder
    body = re.sub(r"(?is)<script\b[^>]*>.*?</script>|<style\b[^>]*>.*?</style>|<!--.*?-->", "", html)
    body_stripped = re.sub(r"<([a-z0-9]+)[^>]*\bdata-i18n=[^>]*>.*?</\1>", "", body, flags=re.S)
    body_stripped = re.sub(r'placeholder="[^"]*"', lambda m: "" if "data-i18n-placeholder" in body_stripped[max(0, m.start() - 180):m.end() + 40] else m.group(0), body_stripped)
    body_stripped = re.sub(
        r"<[a-z0-9]+[^>]*>",
        lambda m: re.sub(r'title="[^"]*"', 'title=""', m.group(0)) if "data-i18n-title" in m.group(0) else m.group(0),
        body_stripped,
    )
    body_stripped = re.sub(r'<button id="btnLangZh(?:Cn|Tw)"[^>]*>[简繁]</button>', "", body_stripped)
    untagged_cjk = re.findall(r"[\u4e00-\u9fff]+", body_stripped)
    assert not untagged_cjk, f"Untagged static CJK in HTML: {untagged_cjk}"

    # 2. 用 Node 真机求值模块化前端 JS 的三语运行时片段，逐项校验所有键、指导文案与转换函数
    i18n_keys = set(re.findall(r'data-i18n="([^"]+)"', html))
    ph_keys = set(re.findall(r'data-i18n-placeholder="([^"]+)"', html))
    title_keys = set(re.findall(r'data-i18n-title="([^"]+)"', html))
    all_dom_keys = sorted(i18n_keys | ph_keys | title_keys)
    assert len(all_dom_keys) >= 120

    script_src = read_dashboard_js_text()

    # 截取纯粹的三语常量与函数片段（STRATEGY_NAMES .. RING_PALETTE + _curLang .. function t），无 DOM 依赖
    m_maps = re.search(r"(?s)(const STRATEGY_NAMES = .*?const RING_PALETTE = [^;]+;)", script_src)
    m_i18n = re.search(r"(?s)(let _curLang = '(?:en|zh-CN)';.*?\nconst I18N = \{.*?\n\};\s*\nfunction t\(key\).*?\n\})", script_src)
    assert m_maps and m_i18n

    js_probe = (
        m_maps.group(1)
        + "\n"
        + m_i18n.group(1)
        + "\nconst domKeys = "
        + json.dumps(all_dom_keys)
        + ";\n"
        + r"""
const assert = (cond, msg) => { if (!cond) { console.error("ASSERT FAIL:", msg); process.exit(2); } };
const cjkRe = /[\u4e00-\u9fff]/;

// 1) 所有 DOM data-i18n / data-i18n-placeholder 键同时存在于 zh-CN 与 en
for (const k of domKeys) {
  assert(typeof I18N['zh-CN'][k] === 'string' && I18N['zh-CN'][k].length > 0, `Missing zh-CN key: ${k}`);
  assert(typeof I18N.en[k] === 'string' && I18N.en[k].length > 0, `Missing en key: ${k}`);
}

// 2) 所有 I18N.en 条目不得含任何汉字
for (const [k, v] of Object.entries(I18N.en)) {
  assert(!cjkRe.test(v), `CJK leaked into I18N.en[${k}]: ${v}`);
}
for (const k of Object.keys(I18N['zh-CN'])) {
  assert(typeof I18N.en[k] === 'string', `zh-CN key ${k} missing in I18N.en`);
}

// 3) 全部 11 策略、5 渠道、8 LLM 英文映射与全英文引导教程均不得含汉字
for (const s of Object.keys(STRATEGY_NAMES)) {
  assert(typeof STRATEGY_NAMES_EN[s] === 'string' && !cjkRe.test(STRATEGY_NAMES_EN[s]), `Bad STRATEGY_NAMES_EN[${s}]`);
}
for (const e of Object.keys(EVENT_NAMES)) {
  assert(typeof EVENT_NAMES_EN[e] === 'string' && !cjkRe.test(EVENT_NAMES_EN[e]), `Bad EVENT_NAMES_EN[${e}]`);
}
for (const v of ['schwab', 'ibkr', 'binance', 'bybit', 'okx']) {
  assert(typeof VENUE_LABEL_EN[v] === 'string' && !cjkRe.test(VENUE_LABEL_EN[v]), `Bad VENUE_LABEL_EN[${v}]`);
  const g = VENUE_GUIDES_EN[v];
  assert(g && g.steps.length >= 4 && !cjkRe.test(JSON.stringify(g)), `CJK in VENUE_GUIDES_EN[${v}]`);
}
for (const p of ['deepseek', 'openai', 'openrouter', 'gemini', 'qwen', 'siliconflow', 'ollama', 'custom']) {
  assert(typeof LLM_LABEL_EN[p] === 'string' && !cjkRe.test(LLM_LABEL_EN[p]), `Bad LLM_LABEL_EN[${p}]`);
  const g = LLM_GUIDES_EN[p];
  assert(g && g.steps.length >= 2 && !cjkRe.test(JSON.stringify(g)), `CJK in LLM_GUIDES_EN[${p}]`);
}

// 4) 简体 -> 繁体台湾/港习惯词与全字符转换检查（无残留简体高频字）
const twSample = toZhTW('模拟盘设置、止损、密钥、缓存、英伟达、硅基流动、北京时间、账户余额');
for (const badChar of ['拟', '盘', '设', '损', '钥', '缓', '伟', '达', '硅', '动', '时', '间', '账', '户', '余', '额']) {
  assert(!twSample.includes(badChar), `Unconverted simplified char '${badChar}' in toZhTW output: ${twSample}`);
}
assert(twSample.includes('模擬盤設定') && twSample.includes('停損') && twSample.includes('金鑰') && twSample.includes('快取') && twSample.includes('輝達') && twSample.includes('矽基流動'), `Bad zh-TW phrases: ${twSample}`);

// 5) localizeBackendText 英文模式下必须清除后台下发的全部常见中文状态、风控雷达警报、H19 说明、复盘诊断与休市提醒
_curLang = 'en';
const backendSamples = [
  '2026-11-26 为美股法定休市日；2026-11-27 为半日市（美东 13:00 收盘）',
  '0.78× 期限防卫',
  '单票极端集中：MU 占比 64.8%',
  'MU 市值 $6,878.59（浮盈亏 -2,456.80 / -26.3%），单票超过总权益 50%，整个账户有效分散度仅 2.2 只股票。',
  '零自有现金（$0.02）：$6,975 可用额为融资借贷',
  '嘉信显示的可用资金 $6,975.00（购买力 $13,950.00）几乎全部是年化 ~11%–13% 的保证金借款，绝不可当作自有现金开新仓或买期权。',
  'PDT 日内交易受限（权益 $10,607 < $25,000，roundTrips=8）',
  '当前日内购买力 $0.00，严禁做当天买入当天卖出的日内当冲交易，否则将触发 90 天账户限制。',
  '波动率期限倒挂风暴（10 个标的近月 IV > 远月 IV）',
  '倒挂标的（30D/90D 比 > 1.0）：MU(1.17), GOOGL(1.04), QQQ(1.20)。市场正在为近期大波动定价，严禁此时裸卖期权或加杠杆抄底。',
  '持仓极端高隐波（30D IV ≥ 60%）：MU(89%), ORCL(84%)',
  '高隐波意味短期大幅跳空风险，请严控单票权重。',
  '全部持仓均不足 100 股，暂不可做备兑看涨 (Covered Call)',
  '美股每张标准期权对应 100 股正股，当前所有持仓均不满足备兑卖权门槛。',
  '由嘉信实时已收盘日线 + SEC EDGAR 公开财报实时计算，绝不碰 holdout/，仅作月度前向观察清单，绝不自动下单。',
  '当前模拟盘尚无已平仓完整交易记录（开仓并平仓后将自动生成胜率与盈亏归因）。',
  '继续保持模拟盘运行；累计至少 10 笔已平仓交易后再结合样本外回测评估 V2 迭代参数。',
  '趋势主升龙头：RS20=+12.3% 63日=+35.0% RSI5=62 量比=1.45',
  '当前为传统金融域，暂跳过 Polymarket 套利雷达',
  'BTCUSDT 240场 Walk-Forward 已更新 · Brier 0.1287 · 胜率 77.8%',
  '5重门禁已自动核验 (3/5) · EIP-712 预览已就绪',
  'Binance WS=在线 · CLOB WS=在线 (32 资产)',
  '自动报价 16 场（双边活跃 0）· 跨期套利 0 组',
  '因果 L2 审计 412 场 (12928 帧) · 纯点差 $+398.44 · 含返佣 $+410.97',
  'PrismMind 5-Agent 自动研投：自动研投 Top 3 候选（可执行 3 · 模式 LLM · 0幻觉）',
  'CLOB 门禁与 EIP-712 预览：5重门禁已自动核验 (3/5) · EIP-712 预览已就绪',
  'PrismMake 实时做市与跨期套利：自动报价 16 场（双边活跃 0）· 跨期套利 0 组',
  'Critic 新增 2 条因果记忆（累计 14）· 策略工坊零未来验证=通过',
  '三市场演化 6 条假设 · 晋升 0 · 孵化 2 · 淘汰 4 · 违规拦截 0',
  '美股演化 2 条假设 · 晋升 0 · 孵化 2 · 淘汰 0',
  '雷曼 800 路径推演完成 · CVaR99 -26.2% · 止损挽回 +50.6% · 存活率 81.6%',
  'SPY GEX 已刷新 · Spot $595.00 · 翻转位 $596.1 · 体制 NEGATIVE_ACCELERATION',
  'NVDA 红蓝投委会 ($0 规则) · 裁决 SCALE_HALF · 校准胜率 62% · 仓位 0.50×',
  'RMT 谱去噪与黎曼测地刷新 · Fisher-Rao 2.420 · 状态 REGIME_SHIFT',
  '抗过拟合审计已刷新 · PBO 12.5% · DSR 94.0%',
  'PrismFlow 3 代进化完成 · OOS IC +0.042 (t=2.15) · DSR 91% · 通过 3 因子',
  '动态宇宙已重扫 · 有效标的 20 只 · Top3: CRWD, AMZN, PLTR (causal_bar_cache)',
  'H19 观察清单校验就绪 · 2026-11-20 · 20 只入选 · Top3: CVX, MA, AAPL',
  'BINANCE 行情矩阵 10 标的已只读刷新（交易执行由独立模拟/实盘进程托管）',
  '三所费率套利雷达已更新 · 发现 0 组跨所基差',
  'BINANCE BTCUSDT 杠杆压力测试矩阵已自动刷新',
  '「传统金融 · 美股」已触发全区点火（并发调度 10 项引擎）',
];
for (const sample of backendSamples) {
  const translated = localizeBackendText(sample);
  assert(!cjkRe.test(translated), `CJK leaked in localizeBackendText('${sample}') -> '${translated}'`);
}

console.log('I18N_PROBE_OK', domKeys.length);
"""
    )
    with tempfile.NamedTemporaryFile("w", suffix=".js", encoding="utf-8", delete=False) as tf:
        tf.write(js_probe)
        tf_path = Path(tf.name)
    try:
        proc = subprocess.run(["node", str(tf_path)], capture_output=True, text=True, check=False)
        assert proc.returncode == 0, f"Node i18n check failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}"
        assert "I18N_PROBE_OK" in proc.stdout
    finally:
        tf_path.unlink(missing_ok=True)


def test_2026_models_settings_radii_and_guide_bottom_layout(tmp_path: Path):
    """验证 8 大 LLM 预设已升级为 2026-11 最新模型（零 2024 过时模型残留）、圆角统一且教程在凭证下方。"""
    import re
    from quant_system.cli.console import build_settings_snapshot
    from quant_system.llm.deepseek_client import MODEL_NAME
    from quant_system.runtime_config import LLM_PROVIDER_PRESETS

    # 1. 全部 8 大厂商 2026-11 默认模型与推荐列表
    assert MODEL_NAME == "deepseek-flash"
    expected_defaults = {
        "deepseek": "deepseek-flash",
        "openai": "gpt-6-luna",
        "openrouter": "anthropic/claude-haiku-5.5",
        "gemini": "gemini-3.8-flash",
        "qwen": "qwen3.8-flash",
        "siliconflow": "deepseek-ai/DeepSeek-V4.1-Flash",
        "ollama": "qwen3.5:9b",
        "custom": "",
    }
    for pid, def_model in expected_defaults.items():
        assert LLM_PROVIDER_PRESETS[pid]["default_model"] == def_model
        assert isinstance(LLM_PROVIDER_PRESETS[pid].get("recommended_models"), (list, tuple))

    assert "gpt-6.2-astra" in LLM_PROVIDER_PRESETS["openai"]["recommended_models"]
    assert "anthropic/claude-fable-5.2" in LLM_PROVIDER_PRESETS["openrouter"]["recommended_models"]
    assert "deepseek-v4-pro" in LLM_PROVIDER_PRESETS["deepseek"]["recommended_models"]
    assert "gemini-4-neon" in LLM_PROVIDER_PRESETS["gemini"]["recommended_models"]

    # /api/settings 快照完整透出 recommended_models 供前端快捷芯片渲染
    snap = build_settings_snapshot(
        config_path=tmp_path / "user_config.json",
        secrets_path=tmp_path / "secrets.bin",
    )
    assert "gpt-6.2-astra" in snap["llm_presets"]["openai"]["recommended_models"]
    assert "anthropic/claude-fable-5.2" in snap["llm_presets"]["openrouter"]["recommended_models"]

    # 2. 核心源码与前端页面零 2024 过时模型 ID 残留
    root = Path(__file__).resolve().parents[2]
    legacy_ids = ("gpt-4o-mini", "gpt-4.1-mini", "claude-3.5-haiku", "gemini-2.5-flash", "DeepSeek-V3", "qwen2.5:7b")
    for rel in (
        "quant_system/runtime_config.py",
        "quant_system/onboarding_guides.py",
        "quant_system/llm/deepseek_client.py",
        "quant_system/dashboard/index.html",
        "quant_system/dashboard/styles.css",
        "quant_system/dashboard/i18n.js",
        "quant_system/dashboard/app_core.js",
        "quant_system/dashboard/app_panels.js",
    ):
        text = (root / rel).read_text(encoding="utf-8")
        for legacy in legacy_ids:
            assert legacy not in text, f"Legacy 2024 model '{legacy}' still present in {rel}"

    # 3. 渠道与 AI 设置页：凭据输入与操作按钮在接入教程上方；渠道卡在 Material You 下圆角 22px、Classic 下还原为 12px；模型芯片容器存在
    html = (root / "quant_system" / "dashboard" / "index.html").read_text(encoding="utf-8")
    css = (root / "quant_system" / "dashboard" / "styles.css").read_text(encoding="utf-8")
    m_venue = re.search(r'(?s)id="pane-venue".*?<!-- 3\. AI 模型网关 -->', html)
    m_llm = re.search(r'(?s)id="pane-llm".*?<!-- 4\. 策略库与标的池 -->', html)
    assert m_venue and m_llm
    venue_pane = m_venue.group(0)
    llm_pane = m_llm.group(0)
    assert venue_pane.index('id="venueSecretFieldsBox"') < venue_pane.index('id="btnSaveVenue"') < venue_pane.index('id="venueGuideContainer"')
    assert llm_pane.index('id="cfgLlmModel"') < llm_pane.index('id="llmModelChips"') < llm_pane.index('id="btnSaveLlm"') < llm_pane.index('id="llmGuideContainer"')

    m_vcard = re.search(r"(?s)\.venue-card\s*\{[^}]+\}", css)
    m_vcard_classic = re.search(r'(?s)html\[data-ui-style="classic"\]\s+\.venue-card\s*\{[^}]+\}', css)
    assert m_vcard and "border-radius: 22px;" in m_vcard.group(0)
    assert m_vcard_classic and "border-radius: 12px;" in m_vcard_classic.group(0)
    assert "#settingsDrawer .cfg-input" in css and "border-radius: 9px;" in css
    assert ".model-chip" in css and "border-radius: 999px;" in css


def test_logo_size_beginner_equity_curve_and_paper_launcher_v090():
    """验证顶栏 Logo 放大、新手权益曲线全宽自适应且清理 .empty 残留、模拟盘启动脚本与版本号均为 v0.35.0。"""
    import re
    import quant_system
    from quant_system.engine.runner import format_startup_banner

    root = Path(__file__).resolve().parents[2]

    # 1. quant_system.__version__ 与启动横幅统一为 v0.35.0
    assert quant_system.__version__ == "0.35.0"
    banner = format_startup_banner(
        mode="paper",
        venue="schwab",
        market_track="us_equity",
        strategy_mode="alpha_stock_swing",
        capital_usd=10_000.0,
        loop_seconds=60,
        llm_enabled=True,
        llm_provider="deepseek",
        llm_model="deepseek-flash",
    )
    assert "PrismQuant v0.35.0" in banner
    assert "deepseek / deepseek-flash" in banner
    assert "SCHWAB" in banner

    # 2. 已全面清理根目录 .bat 脚本，改为标准 CLI 与 docs/USER_MANUAL.md
    assert list(root.glob("*.bat")) == []
    assert (root / "docs" / "USER_MANUAL.md").is_file()
    assert (root / "docs" / "LIVE_TRADING_MANUAL.md").is_file()

    # 3. 顶栏 Logo 放大至 38px，权益曲线取消 max-height: 152px 死锁、动态测宽并清除 .empty 类
    from quant_system.dashboard import read_dashboard_bundle_text

    bundle = read_dashboard_bundle_text()
    m_brand = re.search(r"(?s)\.brand-mark\s*\{[^}]+\}", bundle)
    assert m_brand and "width: 38px;" in m_brand.group(0) and "height: 38px;" in m_brand.group(0)
    assert ".chart-svg { width: 100%; height: auto; display: block; overflow: visible; }" in bundle
    assert "eqBox.classList.remove('empty');" in bundle
    assert "const W = Math.max(560, Math.min(1380," in bundle
    assert "requestAnimationFrame(() => renderCurves(_lastData.curves));" in bundle


def test_cli_english_default_trilingual_logo_new_commands_and_zero_cn_brand(tmp_path: Path):
    """全面验证：全仓库零中文副标、CLI 默认英文 + 三语热切换、TrueColor 半方块 Prism Logo 及 6 项开发者新指令。"""
    from quant_system.cli.i18n import (
        LLM_GUIDES_EN,
        VENUE_GUIDES_EN,
        render_prism_logo_markup,
        to_zh_tw,
    )

    root = Path(__file__).resolve().parents[2]
    cn_brand_sc = "\u68f1\u955c\u91cf\u5316"
    cn_brand_tc = "\u7a1c\u93e1\u91cf\u5316"

    # 1. 全仓库零中文副标护栏（覆盖所有代码、网页、批处理脚本、配置与文档）
    skip_dirs = {".git", ".venv", ".runtime", "__pycache__", ".pytest_cache", "holdout", "node_modules"}
    leaks: list[str] = []
    for p in root.rglob("*"):
        if any(part in skip_dirs for part in p.parts) or not p.is_file():
            continue
        if p.suffix.lower() not in {".py", ".html", ".bat", ".md", ".toml", ".svg"}:
            continue
        txt = p.read_text(encoding="utf-8", errors="ignore")
        if cn_brand_sc in txt or cn_brand_tc in txt:
            leaks.append(str(p.relative_to(root)))
    assert not leaks, f"Chinese brand subtitle leaked in: {leaks}"

    # 2. 半方块 TrueColor 三折面棱镜 Logo 与纯英文 2026 引导校验
    logo_lines = render_prism_logo_markup()
    assert len(logo_lines) == 7
    joined_logo = "\n".join(logo_lines)
    assert "#f8fafc" in joined_logo and "#94a3b8" in joined_logo and "#60a5fa" in joined_logo
    assert any(ch in joined_logo for ch in ("▀", "▄", "█"))
    for vid in ("schwab", "ibkr", "binance", "bybit", "okx"):
        assert vid in VENUE_GUIDES_EN
    for pid in ("deepseek", "openai", "openrouter", "gemini", "qwen", "siliconflow", "ollama", "custom"):
        assert pid in LLM_GUIDES_EN
    assert "deepseek-flash" in " ".join(LLM_GUIDES_EN["deepseek"]["steps"])
    assert "gpt-6.2-astra" in " ".join(LLM_GUIDES_EN["openai"]["steps"])
    assert "anthropic/claude-fable-5.2" in " ".join(LLM_GUIDES_EN["openrouter"]["steps"])
    assert "模擬盤" in to_zh_tw("模拟盘") and "嚴禁" in to_zh_tw("严禁")

    # 3. CLI 默认英文（即便网页配置为 zh-CN）+ 三语热切换 + 6 项专业开发者新命令
    cfg_p = tmp_path / "user_config.json"
    sec_p = tmp_path / "secrets.dpapi.json"
    kill_p = tmp_path / "KILL_SWITCH"
    st_p = tmp_path / "status.json"
    lg_p = tmp_path / "ledger.json"
    radar_p = tmp_path / "risk_radar.json"
    h19_p = tmp_path / "h19_watchlist.json"

    st_p.write_text(json.dumps({"mode": "paper", "equity": 10250.0, "cash": 5000.0, "positions": {}}), encoding="utf-8")
    lg_p.write_text(json.dumps({"initial_capital": 10000.0, "cash": 5000.0, "fills": []}), encoding="utf-8")
    radar_p.write_text(
        json.dumps({
            "generated_utc": "2026-11-26T10:00:00Z",
            "account": {"liquidation_value_usd": 12000.0, "cash_balance_usd": 3000.0, "margin_balance_usd": 0.0, "top1_weight_pct": 35.0, "top3_weight_pct": 80.0, "round_trips": 1},
            "alerts": [],
            "positions": [{"symbol": "NVDA", "weight_pct": 35.0, "quantity": 20, "market_value_usd": 4200.0, "open_pnl_usd": 310.0, "open_pnl_pct": 8.0}],
        }),
        encoding="utf-8",
    )
    h19_p.write_text(
        json.dumps({
            "as_of": "2026-11-25",
            "holdings": [{"rank": 1, "symbol": "NVDA", "weight_pct": 12.5, "score": 0.412, "quality": 0.61, "growth": 0.55, "momentum": 0.34, "safety": 0.15}],
        }),
        encoding="utf-8",
    )

    out: list[str] = []
    cli = QuantDeveloperConsole(
        config_path=cfg_p,
        secrets_path=sec_p,
        kill_switch_path=kill_p,
        status_path=st_p,
        paper_ledger_path=lg_p,
        logs_dir=tmp_path / "logs",
        risk_radar_path=radar_p,
        h19_watchlist_path=h19_p,
        input_fn=lambda _p: "exit",
        print_fn=out.append,
        use_rich=False,
    )
    assert cli.lang == "en"

    # 启动头含 PrismQuant CLI 与 ASCII Logo，无中文泄露
    cli.render_startup_header()
    assert any("PrismQuant CLI v0.35.0 [en]" in x for x in out)
    assert any("/_/" in x for x in out)

    # 模糊拼写纠错 + ? 快捷键
    out.clear()
    assert cli.execute_line("staus") == 1
    assert any("Did you mean" in x and "status" in x for x in out)
    out.clear()
    assert cli.execute_line("?") == 0
    assert any("Keyboard Shortcuts" in x for x in out)

    # doctor $0 自检
    out.clear()
    assert cli.execute_line("doctor --json") == 0
    doc_payload = json.loads(out[-1])
    assert doc_payload["ok"] is True and len(doc_payload["checks"]) >= 6

    # llm model 2026 推荐模型速查
    out.clear()
    assert cli.execute_line("llm use openai") == 0
    assert cli.execute_line("llm model --json") == 0
    llm_m = json.loads(out[-1])
    assert "gpt-6.2-astra" in llm_m["recommended_models"]

    # params diff 仅显示偏离默认参数
    out.clear()
    assert cli.execute_line("params diff") == 0
    assert any("factory defaults" in x for x in out)
    assert cli.execute_line("params set max_positions 4") == 0
    out.clear()
    assert cli.execute_line("params diff --json") == 0
    diff_list = json.loads(out[-1])
    assert len(diff_list) == 1 and diff_list[0]["key"] == "max_positions"

    # radar & watchlist 内置命令
    out.clear()
    assert cli.execute_line("radar") == 0
    assert any("NVDA" in x for x in out)
    out.clear()
    assert cli.execute_line("watchlist 5") == 0
    assert any("NVDA" in x for x in out)

    # lang 三语热切换与持久化
    out.clear()
    assert cli.execute_line("lang zh-CN") == 0
    assert load_runtime_config(cfg_p).cli_language == "zh-CN"
    assert cli.execute_line("guide binance") == 0
    assert any("严禁勾选" in x for x in out)

    out.clear()
    assert cli.execute_line("lang zh-TW") == 0
    assert load_runtime_config(cfg_p).cli_language == "zh-TW"
    assert cli.execute_line("guide binance") == 0
    assert any("嚴禁勾選" in x for x in out)

    out.clear()
    assert cli.execute_line("lang en") == 0
    assert load_runtime_config(cfg_p).cli_language == "en"


def test_pro_mode_rename_and_dedicated_developer_settings_pane(tmp_path: Path):
    """验证界面布局已更名为专业模式 (Pro Mode)，独立开发者设置分区完整落盘，且 dry_run_orders 仅作用于模拟盘。"""
    from datetime import datetime, timezone
    from quant_system.broker.base import Quote
    from quant_system.broker.paper_broker import PaperBroker
    from quant_system.cli.console import apply_settings_update, build_settings_snapshot
    from quant_system.config import settings_for_strategy
    from quant_system.engine.journal import Journal
    from quant_system.engine.runner import TradingRunner
    from quant_system.risk.gate import OrderIntent, RiskState
    from quant_system.runtime_config import UserRuntimeConfig, load_runtime_config

    from quant_system.dashboard import read_dashboard_bundle_text

    bundle = read_dashboard_bundle_text()

    # 1. 前端视图模式已更名为 专业模式 / Pro Mode，并独立新增第 9 分区 开发者设置
    assert "mode_dev_title: '专业模式'" in bundle
    assert "mode_dev_title: 'Pro Mode'" in bundle
    assert "btn_switch_dev: '切至专业模式'" in bundle
    assert "btn_switch_dev: 'Switch to Pro Mode'" in bundle
    assert 'data-tab="developer"' in bundle
    assert 'id="pane-developer"' in bundle
    for dom_id in (
        "cfgDashPort",
        "cfgHttpProxy",
        "cfgApiTimeout",
        "cfgApiRetries",
        "pqCliLang",
        "cfgDryRunOrders",
        "cfgDebugTrace",
        "devEnvGrid",
        "apiProbeOut",
        "rawConfigEditor",
    ):
        assert f'id="{dom_id}"' in bundle

    # 2. 6 项开发者设置真实落盘 + 非法代理 URL 拦截 + runtime_env 零密钥泄露
    cfg_p = tmp_path / "user_config.json"
    sec_p = tmp_path / "secrets.dpapi.json"
    apply_settings_update(
        {
            "config": {
                "ui_mode": "pro",
                "dashboard_port": 8899,
                "http_proxy_url": "socks5://127.0.0.1:10808",
                "api_timeout_seconds": 30,
                "api_max_retries": 5,
                "cli_language": "zh-TW",
                "dry_run_orders": True,
                "debug_trace_payloads": True,
            },
            "secrets": {"deepseek_api_key": "sk-super-secret-dev-test"},
        },
        config_path=cfg_p,
        secrets_path=sec_p,
    )
    cfg = load_runtime_config(cfg_p)
    assert cfg.ui_mode == "dev"  # "pro" alias normalizes cleanly
    assert cfg.dashboard_port == 8899
    assert cfg.http_proxy_url == "socks5://127.0.0.1:10808"
    assert cfg.api_timeout_seconds == 30
    assert cfg.api_max_retries == 5
    assert cfg.cli_language == "zh-TW"
    assert cfg.dry_run_orders is True
    assert cfg.debug_trace_payloads is True

    # 恶意代理协议自动清洗为空
    bad_cfg = UserRuntimeConfig(http_proxy_url="javascript:alert(1)", dashboard_port=80)
    assert bad_cfg.http_proxy_url == ""
    assert bad_cfg.dashboard_port == 1024

    full_snap = build_settings_snapshot(config_path=cfg_p, secrets_path=sec_p)
    assert "runtime_env" in full_snap
    assert full_snap["runtime_env"]["configured_secrets_count"] >= 1
    assert full_snap["runtime_env"]["loopback_only"] is True
    assert "sk-super-secret-dev-test" not in json.dumps(full_snap, ensure_ascii=False)

    # 3. CLI `mode pro` 正常切换
    out: list[str] = []
    cli = QuantDeveloperConsole(
        config_path=cfg_p,
        secrets_path=sec_p,
        kill_switch_path=tmp_path / "KILL",
        print_fn=out.append,
        use_rich=False,
        initial_lang="en",
    )
    assert cli.execute_line("mode beginner") == 0
    assert cli.execute_line("mode pro") == 0
    assert any("Pro Mode" in line for line in out)

    # 4. dry_run_orders 仅作用于模拟盘（记录 dry_run_intent 且不下单），实盘永远强制 False
    broker = PaperBroker(tmp_path / "paper_ledger.json", initial_capital=10_000.0)
    journal = Journal(tmp_path / "logs")
    paper_runner = TradingRunner(
        mode="paper",
        broker=broker,
        market_client=None,
        settings=settings_for_strategy("core_index", capital_usd=10_000.0, mode="paper"),
        journal=journal,
        dry_run_orders=True,
    )
    assert paper_runner.dry_run_orders is True
    now_t = datetime(2026, 11, 25, 16, 0, tzinfo=timezone.utc)
    q_spy = Quote(symbol="SPY", bid=500.0, ask=500.1, last=500.05, timestamp=now_t)
    intent = OrderIntent(symbol="SPY", side="BUY", quote=q_spy, desired_notional=1000.0, reason="dry_run_test")
    rstate = RiskState(
        now=now_t,
        kill_switch_active=False,
        cash=10_000.0,
        positions={},
        open_orders=[],
        orders_today=0,
        daily_pnl=0.0,
        llm_fresh=True,
        llm_lights={"SPY": "green"},
        max_gross_leverage=1.0,
        gross_position_notional=0.0,
        account_equity=10_000.0,
    )
    paper_runner._execute_intent(intent, rstate, now_t, stopped_out=False)
    assert broker.open_orders() == []
    assert broker.fills() == []
    evs = journal.recent_events(limit=5)
    assert any(e.get("event") == "dry_run_intent" for e in evs)

    live_runner = TradingRunner(
        mode="live",
        broker=broker,
        market_client=None,
        settings=settings_for_strategy("core_index", mode="live"),
        journal=journal,
        dry_run_orders=True,
    )
    assert live_runner.dry_run_orders is False




