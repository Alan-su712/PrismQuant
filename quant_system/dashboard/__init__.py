"""PrismQuant 本机网页看板（默认绑定 127.0.0.1:8770，模块化零构建静态资产）。"""

from __future__ import annotations

from pathlib import Path

DASHBOARD_DIR = Path(__file__).resolve().parent
DASHBOARD_ASSET_NAMES: tuple[str, ...] = (
    "index.html",
    "styles.css",
    "i18n.js",
    "app_core.js",
    "app_panels.js",
)
DASHBOARD_JS_NAMES: tuple[str, ...] = (
    "i18n.js",
    "app_core.js",
    "app_panels.js",
)


def read_dashboard_bundle_text() -> str:
    """读取看板完整模块化静态资产文本（HTML + CSS + JS），供静态守护与审计测试统一检索。"""
    return "\n".join(
        (DASHBOARD_DIR / name).read_text(encoding="utf-8")
        for name in DASHBOARD_ASSET_NAMES
    )


def read_dashboard_js_text() -> str:
    """按加载顺序读取看板全部外部 JS 脚本源码。"""
    return "\n".join(
        (DASHBOARD_DIR / name).read_text(encoding="utf-8")
        for name in DASHBOARD_JS_NAMES
    )
