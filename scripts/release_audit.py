#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""发布前脱敏审计 CLI。

用法::

    python scripts/release_audit.py
    python scripts/release_audit.py --json
    python scripts/release_audit.py --wheel dist/prismquant-0.11.0-py3-none-any.whl

block 项存在时退出码为 1，可直接用于 CI 发布门禁。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from quant_system.security.release_audit import (  # noqa: E402
    audit_repository,
    format_report_text,
    report_json,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="PrismQuant 发布前脱敏审计（只读扫描）")
    parser.add_argument("--root", default=str(ROOT), help="仓库根目录（默认自动定位）")
    parser.add_argument("--wheel", default="", help="可选 wheel 路径；默认自动查找 dist/*.whl")
    parser.add_argument("--json", action="store_true", help="输出结构化 JSON")
    parser.add_argument("--no-git", action="store_true", help="不调用 git，直接遍历文件系统（用于测试/临时目录）")
    args = parser.parse_args(argv)

    report = audit_repository(
        args.root,
        wheel=(args.wheel or None),
        use_git=not bool(args.no_git),
    )
    print(report_json(report) if args.json else format_report_text(report))
    return 0 if report.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
