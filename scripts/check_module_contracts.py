"""Kernel 模块依赖契约检查器：防止架构倒流 / 未知模块引用 / 主入口被 import。

规则只检查**模块级 import**（函数内 lazy import 属于允许的可选依赖写法），
检查对象为 `quant_system/**/*.py`，排除测试目录。失败退出码 1，供 CI 使用。
"""

from __future__ import annotations

import argparse
import ast
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
PKG = "quant_system"

# 架构分层：低层包不得 import 上层包（模块级）。数值越大越上层。
LAYER_ORDER = {
    "data": 1,
    "security": 1,
    "broker": 1,
    "crypto_derivs": 1,
    "venues": 1,
    "net": 2,
    "ops": 2,
    "prism_core": 2,
    "research_os": 2,
    "backtest": 3,
    "harness": 4,
    "trading_terminal": 4,
    "agent_bridge": 5,
    "dashboard": 6,
    "cli": 6,
}
# 允许的显式倒流例外（必须写理由，禁止无说明放行）
ALLOWED_REVERSE_EDGES: set[tuple[str, str]] = set()
# 任何模块都不得 import 进程入口
FORBIDDEN_TARGETS = {"__main__"}


def _module_level_imports(tree: ast.Module) -> list[tuple[str, int]]:
    """收集模块级 import（穿透 if/try/with 块，但不进入函数与类）。"""
    out: list[tuple[str, int]] = []

    def walk(node: ast.AST) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.Import):
                for alias in child.names:
                    out.append((alias.name, child.lineno))
            elif isinstance(child, ast.ImportFrom):
                if child.level == 0 and child.module:
                    out.append((child.module, child.lineno))
            elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            else:
                walk(child)

    walk(tree)
    return out


def _top_level_modules(root: Path) -> set[str]:
    pkg = root / PKG
    names: set[str] = set()
    for child in pkg.iterdir():
        if child.is_dir() and (child / "__init__.py").exists():
            names.add(child.name)
        elif child.suffix == ".py" and child.stem != "__init__":
            names.add(child.stem)
    return names


def _layer_of(path: Path, root: Path) -> str:
    rel = path.relative_to(root / PKG)
    return rel.parts[0] if len(rel.parts) > 1 else rel.stem


def check(root: Path = ROOT) -> dict[str, Any]:
    known = _top_level_modules(root)
    violations: list[dict[str, Any]] = []
    modules = 0
    edges = 0
    for path in sorted((root / PKG).rglob("*.py")):
        layer = _layer_of(path, root)
        if layer == "tests":
            continue
        modules += 1
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        except SyntaxError as err:
            violations.append({"file": str(path.relative_to(root)), "line": 0, "kind": "syntax", "detail": str(err)})
            continue
        for mod, lineno in _module_level_imports(tree):
            if not mod.startswith(PKG + "."):
                continue
            rest = mod[len(PKG) + 1 :]
            target = rest.split(".")[0]
            if not target:
                continue
            edges += 1
            rel_file = str(path.relative_to(root))
            if target in FORBIDDEN_TARGETS and layer != "tests":
                violations.append(
                    {"file": rel_file, "line": lineno, "kind": "forbidden-target", "detail": f"不得 import {mod}"}
                )
                continue
            if target not in known:
                violations.append(
                    {"file": rel_file, "line": lineno, "kind": "unknown-module", "detail": f"{mod} 不存在于 {PKG}/"}
                )
                continue
            src_order = LAYER_ORDER.get(layer)
            dst_order = LAYER_ORDER.get(target)
            if (
                src_order is not None
                and dst_order is not None
                and target != layer
                and dst_order > src_order
                and (layer, target) not in ALLOWED_REVERSE_EDGES
            ):
                violations.append(
                    {
                        "file": rel_file,
                        "line": lineno,
                        "kind": "reverse-dependency",
                        "detail": f"{layer}(L{src_order}) -> {target}(L{dst_order}) 属架构倒流；"
                        f"如属必要请改为函数内 lazy import 并登记 ALLOWED_REVERSE_EDGES",
                    }
                )
    return {
        "ok": not violations,
        "modules": modules,
        "module_level_edges": edges,
        "violations": violations,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="PrismQuant kernel module dependency contract checker")
    parser.add_argument("--root", default=str(ROOT), help="仓库根目录")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    args = parser.parse_args(argv)
    report = check(Path(args.root).resolve())
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        status = "PASS" if report["ok"] else "FAIL"
        print(
            f"[module-contracts] {status} · {report['modules']} modules · "
            f"{report['module_level_edges']} module-level edges · {len(report['violations'])} violations"
        )
        for v in report["violations"]:
            print(f"  - {v['file']}:{v['line']} [{v['kind']}] {v['detail']}")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
