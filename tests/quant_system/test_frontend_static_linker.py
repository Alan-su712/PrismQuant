"""PrismQuant 前端静态链接、CSS 变量完整性、零遗留类名与 .bat 启动脚本护栏测试。"""

from __future__ import annotations

from html.parser import HTMLParser
import http.client
from pathlib import Path
import re
import threading
import urllib.request

from quant_system.dashboard.server import create_server

REPO_ROOT = Path(__file__).resolve().parents[2]
DASHBOARD_DIR = REPO_ROOT / "quant_system" / "dashboard"
INDEX_HTML = DASHBOARD_DIR / "index.html"

_EVENT_ATTRS = frozenset({"onclick", "onchange", "oninput", "onkeydown"})
_JS_KEYWORDS_AND_BUILTINS = frozenset({
    "if",
    "for",
    "while",
    "switch",
    "catch",
    "return",
    "Number",
    "String",
    "Boolean",
    "Math",
    "parseInt",
    "parseFloat",
    "encodeURIComponent",
    "decodeURIComponent",
    "confirm",
    "alert",
    "Array",
    "Object",
    "JSON",
})


class _InlineHandlerParser(HTMLParser):
    """提取静态 HTML 标签上的内联事件处理器表达式。"""

    def __init__(self) -> None:
        super().__init__()
        self.handlers: list[tuple[str, str, str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        for attr_name, attr_val in attrs:
            if attr_name and attr_name.lower() in _EVENT_ATTRS and attr_val:
                self.handlers.append((tag, attr_name.lower(), attr_val))


def _load_html_and_script() -> tuple[str, str, str]:
    html = INDEX_HTML.read_text(encoding="utf-8")

    css_chunks: list[str] = []
    linked_css_hrefs: list[str] = []
    for link_tag in re.findall(r"<link\b[^>]*>", html, flags=re.I):
        if not re.search(r'\brel=["\']stylesheet["\']', link_tag, flags=re.I):
            continue
        m_href = re.search(r'\bhref=["\'](/static/[^"\']+)["\']', link_tag, flags=re.I)
        assert m_href is not None, f"Unexpected stylesheet link tag: {link_tag}"
        href = m_href.group(1)
        linked_css_hrefs.append(href)
        rel_name = href.removeprefix("/static/")
        assert "/" not in rel_name and ".." not in rel_name, f"Invalid static CSS path: {href}"
        asset_file = DASHBOARD_DIR / rel_name
        assert asset_file.is_file(), f"Missing referenced static CSS file: {asset_file}"
        content = asset_file.read_text(encoding="utf-8")
        assert content.strip(), f"Empty static CSS file: {asset_file}"
        css_chunks.append(content)
    assert "/static/styles.css" in linked_css_hrefs, "index.html must link /static/styles.css"
    css_chunks.extend(re.findall(r"<style[^>]*>(.*?)</style>", html, flags=re.S | re.I))

    js_chunks: list[str] = []
    linked_js_srcs: list[str] = []
    for m_script in re.finditer(r"<script([^>]*)>(.*?)</script>", html, flags=re.S | re.I):
        attrs, inline_body = m_script.group(1), m_script.group(2)
        m_src = re.search(r'\bsrc=["\'](/static/[^"\']+)["\']', attrs, flags=re.I)
        if m_src is not None:
            src = m_src.group(1)
            linked_js_srcs.append(src)
            rel_name = src.removeprefix("/static/")
            assert "/" not in rel_name and ".." not in rel_name, f"Invalid static JS path: {src}"
            asset_file = DASHBOARD_DIR / rel_name
            assert asset_file.is_file(), f"Missing referenced static JS file: {asset_file}"
            content = asset_file.read_text(encoding="utf-8")
            assert content.strip(), f"Empty static JS file: {asset_file}"
            js_chunks.append(content)
        else:
            js_chunks.append(inline_body)
    assert linked_js_srcs == [
        "/static/i18n.js",
        "/static/kline_chart.js",
        "/static/research_os.js",
        "/static/trading_terminal.js",
        "/static/risk_center.js",
        "/static/app_core.js",
        "/static/settings_extras.js",
        "/static/app_panels.js",
        "/static/onboarding.js",
    ], f"Unexpected modular JS load order in index.html: {linked_js_srcs}"

    return html, "\n".join(css_chunks), "\n".join(js_chunks)


def _extract_defined_js_functions(js: str) -> set[str]:
    defined: set[str] = set()
    defined.update(re.findall(r"(?:async\s+)?function\s+([A-Za-z_$][\w$]*)\s*\(", js))
    defined.update(
        re.findall(
            r"(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s+)?(?:function\b|\([^)]*\)\s*=>|[A-Za-z_$][\w$]*\s*=>)",
            js,
        )
    )
    defined.update(re.findall(r"window\.([A-Za-z_$][\w$]*)\s*=", js))
    return defined


def test_inline_event_handlers_all_defined_in_script() -> None:
    """所有静态与动态模板内联事件处理器调用的函数必须在 <script> 中有定义。"""
    html, _css, js = _load_html_and_script()
    defined_funcs = _extract_defined_js_functions(js)

    # 1. 静态 HTML 中的内联事件
    html_no_script = re.sub(r"<script[^>]*>.*?</script>", "", html, flags=re.S)
    parser = _InlineHandlerParser()
    parser.feed(html_no_script)
    assert len(parser.handlers) > 0, "未解析到任何内联事件处理器，检查解析器"

    missing_static: list[tuple[str, str, str, str]] = []
    for tag, attr, expr in parser.handlers:
        for fn in re.findall(r"(?<![.\w$])([A-Za-z_$][\w$]*)\s*\(", expr):
            if fn in _JS_KEYWORDS_AND_BUILTINS:
                continue
            if fn not in defined_funcs:
                missing_static.append((tag, attr, fn, expr))
    assert missing_static == [], f"静态 HTML 存在未定义内联事件函数: {missing_static}"

    # 2. JS 模板字符串中的内联事件
    missing_dynamic: list[tuple[str, str, str]] = []
    for attr in sorted(_EVENT_ATTRS):
        for m in re.finditer(rf"{attr}=([\"'])(.*?)\1", js, flags=re.S):
            expr = m.group(2)
            for fn in re.findall(r"(?<![.\w$])([A-Za-z_$][\w$]*)\s*\(", expr):
                if fn in _JS_KEYWORDS_AND_BUILTINS:
                    continue
                if fn not in defined_funcs:
                    missing_dynamic.append((attr, fn, expr))
    assert missing_dynamic == [], f"JS 模板存在未定义内联事件函数: {missing_dynamic}"


def test_all_render_calls_defined_in_script() -> None:
    """<script> 中所有 renderXxx(...) 调用必须 100% 在 <script> 中有定义。"""
    _html, _css, js = _load_html_and_script()
    defined_funcs = _extract_defined_js_functions(js)

    # 排除方法调用 obj.renderXxx( 与函数定义头 function renderXxx(
    js_without_defs = re.sub(r"(?:async\s+)?function\s+render[A-Z]\w*\s*\(", "", js)
    render_calls = sorted(set(re.findall(r"(?<![.\w$])(render[A-Z]\w*)\s*\(", js_without_defs)))
    assert len(render_calls) >= 20, f"预期至少 20 个 renderXxx 调用，实际仅 {len(render_calls)}"

    missing_renders = [fn for fn in render_calls if fn not in defined_funcs]
    assert missing_renders == [], f"存在未定义的 renderXxx 调用: {missing_renders}"


def test_all_css_custom_properties_defined() -> None:
    """页面及动态模板内所有 var(--xxx) 引用的 CSS 自定义属性必须 100% 在 styles.css 中有定义。"""
    html, css, js = _load_html_and_script()
    defined_vars = set(re.findall(r"(--[a-zA-Z0-9_-]+)\s*:", css))
    assert "--sub-bg" in defined_vars
    assert "--font-code" in defined_vars
    assert "--mono" in defined_vars

    combined_markup = html + "\n" + css + "\n" + js
    html_and_js = html + "\n" + js
    used_vars = sorted(set(re.findall(r"var\((--[a-zA-Z0-9_-]+)", combined_markup)))
    undefined_css_vars = [v for v in used_vars if v not in defined_vars]
    assert undefined_css_vars == [], f"存在未定义的 CSS 变量: {undefined_css_vars}"
    assert "var(--bg)" not in html_and_js, "不应遗留未定义变量 var(--bg)"
    assert "var(--mono)" not in html_and_js, "应统一使用 var(--font-code) 替代 var(--mono)"


def test_zero_legacy_lk_lv_ls_classes() -> None:
    """页面与 JS 动态模板中不得遗留未定义的 lk / lv / ls 类名。"""
    html, _css, js = _load_html_and_script()
    html_and_js = html + "\n" + js
    legacy_hits = re.findall(r'class=["\'][^"\']*\b(lk|lv|ls)\b[^"\']*["\']', html_and_js)
    assert legacy_hits == [], f"遗留未定义类名: {legacy_hits}"


def test_zero_root_bat_launchers_and_manuals_present() -> None:
    """根目录不得残留 .bat 批处理脚本，全面由标准 CLI 与 docs/ 双手册承接。"""
    bat_files = sorted(REPO_ROOT.glob("*.bat"))
    assert bat_files == [], f"根目录不应残留 .bat 文件: {[p.name for p in bat_files]}"

    user_manual = (REPO_ROOT / "docs" / "USER_MANUAL.md").read_text(encoding="utf-8")
    live_manual = (REPO_ROOT / "docs" / "LIVE_TRADING_MANUAL.md").read_text(encoding="utf-8")
    for cmd in (
        "prismquant up",
        "prismquant dashboard --open",
        "prismquant paper",
        "prismquant crypto-paper",
        "prismquant console",
        "prismquant connect",
        "prismquant risk-radar",
        "prismquant collect-options",
        "prismquant h19-watchlist",
        "prismquant evolve-report",
        "prismquant reset-paper",
        "prismquant kill",
        "prismquant resume",
    ):
        assert cmd in user_manual, f"docs/USER_MANUAL.md 缺少关键命令: {cmd}"
    assert "KILL" in live_manual and "EIP-712" in live_manual and "ISOLATED" in live_manual


def test_manuals_api_schwab_oauth_prediction_live_and_manual_gate(tmp_path: Path, monkeypatch) -> None:
    """验证双手册 API、实盘强制阅读门禁、预测实盘开关、嘉信网页 OAuth 及 CLI 新指令。"""
    import json
    import urllib.error
    from quant_system.cli.console import QuantDeveloperConsole
    from quant_system.runtime_config import UserRuntimeConfig, save_runtime_config

    cfg_p = tmp_path / "user_config.json"
    save_runtime_config(UserRuntimeConfig(venue="schwab"), cfg_p)
    srv = create_server(
        "127.0.0.1",
        0,
        status_path=tmp_path / "status.json",
        paper_ledger_path=tmp_path / "paper_ledger.json",
        live_ledger_path=tmp_path / "live_ledger.json",
        runtime_config_path=cfg_p,
        secrets_path=tmp_path / "secrets.bin",
    )
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{srv.server_port}"

        def _post(path: str, payload: dict) -> tuple[int, dict]:
            req = urllib.request.Request(
                f"{base}{path}",
                data=json.dumps(payload).encode("utf-8"),
                method="POST",
                headers={"Content-Type": "application/json", "Origin": base, "X-AIQ-Token": srv.csrf_token},
            )
            try:
                with urllib.request.urlopen(req, timeout=5) as resp:
                    return resp.status, json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as err:
                return err.code, json.loads(err.read().decode("utf-8"))

        # 1) GET /api/docs/manuals 返回完整命令与实盘手册
        with urllib.request.urlopen(f"{base}/api/docs/manuals", timeout=5) as resp:
            docs = json.loads(resp.read().decode("utf-8"))
        assert docs["ok"] is True
        assert len(docs["cli_commands"]) >= 3
        assert "LIVE_TRADING_MANUAL" in docs["live_manual_path"]
        assert len(docs["live_manual_md"]) > 300

        # 2) /api/execution-mode 生产态未勾选必读实盘手册必须 400 LIVE_MANUAL_REQUIRED
        c_m, d_m = _post(
            "/api/execution-mode",
            {"mode": "live", "acknowledge_risk": True, "confirm_phrase": "确认实盘", "live_manual_read": False},
        )
        assert c_m == 400 and d_m["code"] == "LIVE_MANUAL_REQUIRED"

        # 3) /api/prediction/live-mode 未读手册 -> 400；未达标 Live Gate -> 403；达标后解锁 -> 200；切回模拟盘 -> 200
        c_p1, d_p1 = _post(
            "/api/prediction/live-mode",
            {"mode": "live", "acknowledge_risk": True, "confirm_phrase": "确认实盘", "live_manual_read": False},
        )
        assert c_p1 == 400 and d_p1["code"] == "LIVE_MANUAL_REQUIRED"
        c_p_blk, d_p_blk = _post(
            "/api/prediction/live-mode",
            {"mode": "live", "acknowledge_risk": True, "confirm_phrase": "确认实盘", "live_manual_read": True},
        )
        assert c_p_blk == 403 and d_p_blk["code"] == "PREDICTION_LIVE_GATE_BLOCKED"
        from quant_system.prediction import clob_live_executor as _pred_cle

        monkeypatch.setattr(
            _pred_cle,
            "evaluate_prediction_live_gate",
            lambda **kw: {"live_unlocked": True, "passed_count": 5, "total_count": 5, "checks": []},
        )
        c_p2, d_p2 = _post(
            "/api/prediction/live-mode",
            {"mode": "live", "acknowledge_risk": True, "confirm_phrase": "确认实盘", "live_manual_read": True},
        )
        assert c_p2 == 200 and d_p2["prediction_live_enabled"] is True
        c_p3, d_p3 = _post("/api/prediction/live-mode", {"mode": "paper"})
        assert c_p3 == 200 and d_p3["prediction_live_enabled"] is False

        # 4) /api/schwab/oauth/start & complete（monkeypatch 隔离真实网络）
        from quant_system.broker import schwab_oauth

        monkeypatch.setattr(
            schwab_oauth,
            "begin_web_oauth_session",
            lambda **kw: {"ok": True, "session_id": "sid-test", "authorization_url": "https://api.schwabapi.com/v1/oauth/authorize?client_id=demo", "callback_url": "https://127.0.0.1", "expires_in_sec": 600},
        )
        monkeypatch.setattr(
            schwab_oauth,
            "complete_web_oauth_session",
            lambda **kw: {"ok": True, "schwab_oauth_ready": True, "verified": True, "message": "SPY 连通正常"},
        )
        c_s1, d_s1 = _post("/api/schwab/oauth/start", {})
        assert c_s1 == 200 and d_s1["session_id"] == "sid-test"
        c_s2, d_s2 = _post("/api/schwab/oauth/complete", {"session_id": "sid-test", "callback_url": "https://127.0.0.1/?code=abc"})
        assert c_s2 == 200 and d_s2["verified"] is True

        # 5) CLI 操作台 commands / live-manual / schwab status
        out: list[str] = []
        cli = QuantDeveloperConsole(config_path=cfg_p, print_fn=out.append, use_rich=False, initial_lang="zh-CN")
        assert cli.execute_line("commands --json") == 0
        assert cli.execute_line("live-manual --json") == 0
        assert cli.execute_line("schwab status --json") == 0
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=3)


def test_dashboard_modular_assets_served_over_http(tmp_path: Path) -> None:
    """验证 DashboardServer 白名单路由提供 index.html 与模块化静态资源，并阻断任意路径穿越。"""
    srv = create_server(
        "127.0.0.1",
        0,
        status_path=tmp_path / "status.json",
        paper_ledger_path=tmp_path / "paper_ledger.json",
        live_ledger_path=tmp_path / "live_ledger.json",
        runtime_config_path=tmp_path / "user_config.json",
        secrets_path=tmp_path / "secrets.json",
    )
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{srv.server_port}"
    try:
        with urllib.request.urlopen(f"{base}/", timeout=5) as resp:
            assert resp.status == 200
            assert "text/html" in (resp.headers.get("Content-Type") or "")
            assert resp.headers.get("Cache-Control") == "no-store"
            root_body = resp.read().decode("utf-8")
            assert f'window.__PQ_BOOTSTRAP_CSRF__ = "{srv.csrf_token}";' in root_body
            assert "__CSRF_TOKEN__" not in root_body
            assert "__AIQ_CSRF_TOKEN__" not in root_body

        with urllib.request.urlopen(f"{base}/static/styles.css", timeout=5) as resp:
            assert resp.status == 200
            assert resp.headers.get("Content-Type") == "text/css; charset=utf-8"
            assert resp.headers.get("Cache-Control") == "no-store"
            css_body = resp.read().decode("utf-8")
            assert len(css_body) > 10_000 and ":root" in css_body

        for js_route in ("/static/i18n.js", "/static/trading_terminal.js", "/static/app_core.js", "/static/app_panels.js"):
            with urllib.request.urlopen(f"{base}{js_route}", timeout=5) as resp:
                assert resp.status == 200
                assert resp.headers.get("Content-Type") == "application/javascript; charset=utf-8"
                assert resp.headers.get("Cache-Control") == "no-store"
                js_body = resp.read().decode("utf-8")
                assert len(js_body) > 5_000

        for bad_path in ("/static/../server.py", "/static/%2e%2e/server.py", "/static/nonexistent.js"):
            conn = http.client.HTTPConnection("127.0.0.1", srv.server_port, timeout=5)
            try:
                conn.request("GET", bad_path, headers={"Host": f"127.0.0.1:{srv.server_port}"})
                bad_resp = conn.getresponse()
                bad_text = bad_resp.read().decode("utf-8", errors="replace")
                assert bad_resp.status == 404, f"Expected 404 on {bad_path}, got {bad_resp.status}"
                assert "DashboardServer" not in bad_text
            finally:
                conn.close()
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=3)
