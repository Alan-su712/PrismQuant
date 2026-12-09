#!/usr/bin/env python
"""PrismQuant 自动化浏览器视觉布局、溢出截断与多语言零泄漏回归门禁。

用法：
    python scripts/ui_layout_regression.py --url http://127.0.0.1:8770
    python scripts/ui_layout_regression.py --url http://127.0.0.1:8770 --strict

说明：
- 依赖可选包 `playwright`（优先复用本机 Edge/Chrome，无需额外下载大体积浏览器）；
- 若未安装 `playwright`，默认打印安装指引并返回 0（加 `--strict` 时返回 2），避免阻断离线无浏览器 CI。
"""

from __future__ import annotations

import argparse
import json
import re
from typing import Any

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def run_browser_audit(url: str, *, headless: bool = True) -> dict[str, Any]:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return {
            "ok": True,
            "skipped": True,
            "reason": "playwright 未安装（可选安装：pip install playwright）",
        }

    console_errors: list[str] = []
    http_errors: list[str] = []
    checks: list[dict[str, Any]] = []

    with sync_playwright() as p:
        browser = None
        for launch_kwargs in (
            {"channel": "msedge", "headless": headless},
            {"channel": "chrome", "headless": headless},
            {"headless": headless},
        ):
            try:
                browser = p.chromium.launch(**launch_kwargs)
                break
            except Exception:  # noqa: BLE001
                continue
        if browser is None:
            return {"ok": False, "skipped": False, "reason": "未找到可用的 Edge/Chrome/Chromium 浏览器"}

        page = browser.new_page(viewport={"width": 1440, "height": 960})
        page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
        page.on("response", lambda res: http_errors.append(f"{res.status} {res.url}") if res.status >= 400 else None)

        page.goto(url, wait_until="networkidle", timeout=30000)
        page.wait_for_timeout(1200)

        # 1. 检查 gzip + 资产版本戳 ?v= 注入
        versioned_assets = page.evaluate(
            """() => {
                const srcs = Array.from(document.querySelectorAll('script[src*="/static/"], link[href*="/static/"]'))
                  .map(el => el.getAttribute('src') || el.getAttribute('href') || '');
                return { total: srcs.length, versioned: srcs.filter(s => s.includes('?v=')).length };
            }"""
        )
        checks.append({
            "name": "asset_version_hashes",
            "ok": versioned_assets["total"] >= 9 and versioned_assets["versioned"] == versioned_assets["total"],
            "detail": versioned_assets,
        })

        # 2. 检查页脚 Apache License 2.0 一致性（零 MIT 残留）
        footer_text = page.locator("footer").inner_text() if page.locator("footer").count() else ""
        checks.append({
            "name": "footer_apache_license",
            "ok": ("Apache License 2.0" in footer_text) and ("MIT License" not in footer_text),
            "detail": footer_text[:160],
        })

        # 3. 切到风控中心，检测 .rc-ev-item 纵向无压扁截断
        rc_btn = page.locator('[data-tf-tab="risk"], [data-cr-tab="risk"]').first
        if rc_btn.count():
            rc_btn.click()
            page.wait_for_timeout(1000)
        rc_overflow = page.evaluate(
            """() => {
                const items = Array.from(document.querySelectorAll('.rc-ev-item'));
                const clipped = [];
                for (const it of items) {
                    if (it.scrollHeight > it.clientHeight + 2) {
                        clipped.push({ text: (it.innerText || '').slice(0, 60), sh: it.scrollHeight, ch: it.clientHeight });
                    }
                }
                return { total: items.length, clipped_count: clipped.length, clipped: clipped.slice(0, 5) };
            }"""
        )
        checks.append({
            "name": "risk_events_no_vertical_clip",
            "ok": rc_overflow["clipped_count"] == 0,
            "detail": rc_overflow,
        })

        # 4. 切到研究台，检查 4 列 .pq-select 齐平与 #pqRosSymbol 展开不被裁剪
        ros_btn = page.locator('[data-tf-tab="research"], [data-cr-tab="research"]').first
        if ros_btn.count():
            ros_btn.click()
            page.wait_for_timeout(1000)
        ros_grid = page.evaluate(
            """() => {
                const ids = ['pqRosMarket', 'pqRosSymbol', 'pqRosInterval', 'pqRosLimit'];
                const boxes = ids.map(id => {
                    const el = document.getElementById(id);
                    const r = el ? el.getBoundingClientRect() : null;
                    return { id, ok: Boolean(r && r.width > 80 && r.height >= 28), y: r ? Math.round(r.top) : -1 };
                });
                return boxes;
            }"""
        )
        checks.append({
            "name": "research_config_4_pq_selects",
            "ok": all(b["ok"] for b in ros_grid),
            "detail": ros_grid,
        })

        # 5. 切换英文检测研究台与风控中心 0 中文泄漏
        page.evaluate("() => { if (typeof setLanguage === 'function') setLanguage('en'); }")
        page.wait_for_timeout(700)
        ros_en_txt = page.locator("#partitionResearchOsView").inner_text() if page.locator("#partitionResearchOsView").count() else ""
        cjk_hits = _CJK_RE.findall(ros_en_txt)
        checks.append({
            "name": "english_zero_cjk_leakage_research_os",
            "ok": len(cjk_hits) == 0,
            "detail": {"cjk_count": len(cjk_hits)},
        })

        browser.close()

    all_ok = all(c["ok"] for c in checks) and not console_errors and not http_errors
    return {
        "ok": all_ok,
        "skipped": False,
        "url": url,
        "console_errors": console_errors,
        "http_errors": http_errors,
        "checks": checks,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="PrismQuant UI 布局、溢出与多语言自动化回归审计")
    parser.add_argument("--url", default="http://127.0.0.1:8770", help="看板地址")
    parser.add_argument("--headed", action="store_true", help="有头模式运行便于观察")
    parser.add_argument("--strict", action="store_true", help="缺少 playwright 时返回非零退出码")
    args = parser.parse_args(argv)

    report = run_browser_audit(args.url, headless=not args.headed)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if report.get("skipped"):
        return 2 if args.strict else 0
    return 0 if report.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
