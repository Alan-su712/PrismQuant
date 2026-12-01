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
        "/static/app_core.js",
        "/static/app_panels.js",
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


def test_root_bat_launchers_utf8_and_prismquant_entrypoint() -> None:
    """根目录所有 .bat 文件必须为无 BOM UTF-8、使用 -m prismquant 且不含旧路径或旧模块入口。"""
    bat_files = sorted(REPO_ROOT.glob("*.bat"))
    assert len(bat_files) >= 9, f"根目录 .bat 文件数量异常: {[p.name for p in bat_files]}"

    for bat in bat_files:
        raw = bat.read_bytes()
        assert not raw.startswith(b"\xef\xbb\xbf"), f"{bat.name} 不应包含 UTF-8 BOM"
        content = raw.decode("utf-8")
        assert "chcp 65001" in content, f"{bat.name} 缺少 chcp 65001"
        assert "-m prismquant" in content, f"{bat.name} 必须使用 -m prismquant 入口"
        assert "-m quant_system" not in content, f"{bat.name} 不得遗留旧入口 -m quant_system"
        assert "AI Quant" not in content, f"{bat.name} 不得遗留旧品牌路径 AI Quant"

    # 校验本次升级的 9 个核心脚本标题与紧急停止 MFA 说明
    upgraded_bats = [
        "紧急停止.bat",
        "系统体检.bat",
        "重置模拟盘(1万刀).bat",
        "重新授权嘉信.bat",
        "持仓风控雷达.bat",
        "生成H19选股清单.bat",
        "采集期权链.bat",
        "打开看板.bat",
        "一键启动模拟盘+看板.bat",
    ]
    for name in upgraded_bats:
        text = (REPO_ROOT / name).read_text(encoding="utf-8")
        assert "title PrismQuant · " in text, f"{name} 窗口标题应统一为 PrismQuant · <功能名>"
        assert "V1.0" not in text, f"{name} 不应遗留 V1.0 版本号"
        if name != "一键启动模拟盘+看板.bat":
            assert "V0.9.0" not in text, f"{name} 不应混杂 V0.9.0 版本号"

    kill_text = (REPO_ROOT / "紧急停止.bat").read_text(encoding="utf-8")
    assert "pquant resume" in kill_text and "MFA" in kill_text, "紧急停止.bat 应包含清零与 pquant resume MFA 恢复说明"


def test_dashboard_modular_assets_served_over_http(tmp_path: Path) -> None:
    """验证 DashboardServer 白名单路由提供 index.html 与模块化静态资源，并阻断任意路径穿越。"""
    srv = create_server(
        "127.0.0.1",
        0,
        status_path=tmp_path / "status.json",
        paper_ledger_path=tmp_path / "paper_ledger.json",
        live_ledger_path=tmp_path / "live_ledger.json",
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

        for js_route in ("/static/i18n.js", "/static/app_core.js", "/static/app_panels.js"):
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
