#!/usr/bin/env python
"""只读前端可维护性审计（不会修改任何运行时 JS/HTML/CSS）。

用途：
1. 记录每个 dashboard JS 文件的体量、顶层函数数量（拆分前必须先量化）；
2. 检查 index.html 里所有 data-i18n / data-i18n-placeholder / data-i18n-title 键
   是否都在 i18n.js 的 zh-CN 字典中定义；
3. 对照体积预算给出 warn/失败（CI 里作为“别把单文件养到 1MB”的护栏）。

为什么不做自动拆分：拆分 595KB 的 app_panels.js 需要真正的 JS AST（esprima/acorn），
用正则/手写扫描器切代码块会切错并引入运行时错误；本脚本只做安全审计。

用法：
    python scripts/frontend_audit.py                # 人类可读报告
    python scripts/frontend_audit.py --json         # 机器可读（CI/测试用）
    python scripts/frontend_audit.py --root .       # 指定仓库根
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

JS_FILES = (
    "i18n.js",
    "kline_chart.js",
    "research_os.js",
    "trading_terminal.js",
    "risk_center.js",
    "app_core.js",
    "frontier_lab.js",
    "settings_extras.js",
    "app_panels.js",
)

# 体积预算：硬上限只在明显失控时失败；warn 阈值提醒拆分/收敛。
SINGLE_FILE_WARN_BYTES = 520_000
SINGLE_FILE_HARD_BYTES = 650_000
TOTAL_JS_WARN_BYTES = 1_550_000
TOTAL_JS_HARD_BYTES = 1_750_000

_FUNC_RE = re.compile(
    r"^(?:function\s+([A-Za-z_$][\w$]*)\s*\(|"
    r"(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s*)?(?:function\s*\(|\([^)]*\)\s*=>|[A-Za-z_$][\w$]*\s*=>))",
    re.M,
)
_I18N_KEY_RE = re.compile(r'data-i18n(?:-placeholder|-title)?="([^"]+)"')
_DICT_KEY_RE = re.compile(
    r"(?:[{,]\s*)(?:'([^']+)'|\"([^\"]+)\"|([A-Za-z_$][\w$]*))\s*:",
    re.M,
)


def _dashboard_dir(root: Path) -> Path:
    return root / "quant_system" / "dashboard"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def scan_js_files(root: Path) -> list[dict]:
    dash = _dashboard_dir(root)
    out: list[dict] = []
    for name in JS_FILES:
        p = dash / name
        if not p.exists():
            continue
        text = _read(p)
        funcs = [a or b for a, b in _FUNC_RE.findall(text)]
        out.append(
            {
                "file": name,
                "bytes": p.stat().st_size,
                "lines": text.count("\n") + 1,
                "top_level_functions": len(funcs),
                "functions": sorted(set(funcs)),
            }
        )
    return out


def load_order(root: Path) -> list[str]:
    """从 index.html 读取外链 JS 的加载顺序（只做报告，不做断言）。"""
    html = _read(_dashboard_dir(root) / "index.html")
    return [m for m in re.findall(r'<script[^>]+src="/static/([^"]+\.js)"', html)]


def i18n_status(root: Path) -> dict:
    dash = _dashboard_dir(root)
    html = _read(dash / "index.html")
    i18n = _read(dash / "i18n.js")
    dom_keys = sorted(set(_I18N_KEY_RE.findall(html)))
    try:
        i18n_obj = i18n.index("const I18N = {")
        zh_start = i18n.find("'zh-CN'", i18n_obj)
        if zh_start < 0:
            zh_start = i18n.find('"zh-CN"', i18n_obj)
        en_start = i18n.find("en: {", zh_start if zh_start >= 0 else i18n_obj)
        if zh_start < 0 or en_start < 0 or en_start <= zh_start:
            raise ValueError
    except ValueError:
        return {"dom_keys": dom_keys, "missing_keys": [], "error": "i18n.js 结构变化，无法定位 zh-CN/en 字典"}
    zh_block = i18n[zh_start:en_start]
    defined = {a or b or c for a, b, c in _DICT_KEY_RE.findall(zh_block)}
    missing = [k for k in dom_keys if k not in defined]
    return {"dom_keys": dom_keys, "defined_key_count": len(defined), "missing_keys": missing}


def budget_status(files: list[dict]) -> dict:
    warns: list[str] = []
    fails: list[str] = []
    total = sum(f["bytes"] for f in files)
    for f in files:
        if f["bytes"] > SINGLE_FILE_HARD_BYTES:
            fails.append(f"{f['file']} 超过硬上限 {SINGLE_FILE_HARD_BYTES} bytes（{f['bytes']}）")
        elif f["bytes"] > SINGLE_FILE_WARN_BYTES:
            warns.append(f"{f['file']} 超过建议体积 {SINGLE_FILE_WARN_BYTES} bytes（{f['bytes']}），考虑按功能收敛")
    if total > TOTAL_JS_HARD_BYTES:
        fails.append(f"dashboard JS 总量 {total} bytes 超过硬上限 {TOTAL_JS_HARD_BYTES}")
    elif total > TOTAL_JS_WARN_BYTES:
        warns.append(f"dashboard JS 总量 {total} bytes 超过建议值 {TOTAL_JS_WARN_BYTES}")
    return {"total_bytes": total, "warns": warns, "fails": fails, "ok": not fails}


def audit(root: Path) -> dict:
    files = scan_js_files(root)
    i18n = i18n_status(root)
    budget = budget_status(files)
    return {
        "ok": budget["ok"],
        "root": str(root.resolve()),
        "files": files,
        "load_order": load_order(root),
        "i18n": i18n,
        "budget": budget,
    }


def format_report(report: dict) -> str:
    lines = ["", "前端可维护性审计（只读）", "=" * 62]
    for f in report["files"]:
        lines.append(
            f"  {f['file']:<20} {f['bytes']:>9,} B  {f['lines']:>6} 行  顶层函数 {f['top_level_functions']:>4}"
        )
    budget = report["budget"]
    lines.append(f"  合计: {budget['total_bytes']:,} B")
    lines.append("")
    lines.append("加载顺序: " + " → ".join(report["load_order"]))
    i18n = report["i18n"]
    lines.append(f"i18n: DOM 键 {len(i18n.get('dom_keys', []))} 个, 未定义 {len(i18n.get('missing_keys', []))} 个")
    for key in i18n.get("missing_keys", [])[:20]:
        lines.append(f"  [缺失] {key}")
    for w in budget["warns"]:
        lines.append(f"  [WARN] {w}")
    for f in budget["fails"]:
        lines.append(f"  [FAIL] {f}")
    lines.append("")
    lines.append("结果: ✅ 通过" if report["ok"] else "结果: ❌ 未通过")
    lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    for _stream in (sys.stdout, sys.stderr):
        try:
            _enc = getattr(_stream, "encoding", None)
            if _enc and _enc.lower().replace("_", "-") != "utf-8" and hasattr(_stream, "reconfigure"):
                _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
    parser = argparse.ArgumentParser(description="只读前端可维护性审计")
    parser.add_argument("--root", default=".", help="仓库根目录（默认当前目录）")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    args = parser.parse_args(argv)

    root = Path(args.root)
    if not _dashboard_dir(root).is_dir():
        print(f"[frontend-audit] 找不到 {_dashboard_dir(root)}", file=sys.stderr)
        return 2

    report = audit(root)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(format_report(report))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
