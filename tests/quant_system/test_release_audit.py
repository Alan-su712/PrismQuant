# -*- coding: utf-8 -*-
"""发布前脱敏审计（release_audit）的阻断/告警判定与 wheel 检查测试。"""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

from quant_system.security.release_audit import (
    audit_entries,
    audit_repository,
    format_report_text,
    report_json,
)

GITIGNORE = "\n".join(
    [
        ".runtime/",
        "research/data_layer/output/",
        "*.parquet",
        "*.duckdb",
        "*.pqkey",
        "dist/",
        "",
    ]
)


def _clean_repo(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "README.md").write_text("# demo\n", encoding="utf-8")
    (root / "pyproject.toml").write_text("[project]\nname='demo'\n", encoding="utf-8")
    (root / ".gitignore").write_text(GITIGNORE, encoding="utf-8")
    pkg = root / "quant_system" / "security"
    pkg.mkdir(parents=True)
    (pkg / "release_keys.json").write_text(json.dumps({"keys": []}), encoding="utf-8")
    return root


def _wheel(tmp_path: Path, entries: dict[str, bytes]) -> Path:
    wheel_dir = tmp_path / "dist"
    wheel_dir.mkdir(exist_ok=True)
    wheel = wheel_dir / "prismquant-0.11.0-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w") as zf:
        for name, payload in entries.items():
            zf.writestr(name, payload)
    return wheel


def test_audit_entries_blocks_data_and_secrets():
    findings = audit_entries(
        [
            ("research/data_layer/output/factor.parquet", 10),
            ("quant_system/security/release_keys.json", 10),
            ("research/trials.csv", 10),
            ("research/data_layer/output/coverage_rows.csv", 10),
            ("research/data_layer/output_v2/spots.json", 10),
            ("deploy/id_ed25519", 10),
            ("README.md", 10),
        ]
    )
    blocked = {f.path for f in findings if f.severity == "block"}
    warns = {f.path for f in findings if f.severity == "warn"}
    assert "research/data_layer/output/factor.parquet" in blocked
    assert "research/data_layer/output/coverage_rows.csv" in blocked
    assert "research/data_layer/output_v2/spots.json" not in blocked
    assert "research/data_layer/output_v2/spots.json" in warns
    assert "deploy/id_ed25519" in blocked
    assert "quant_system/security/release_keys.json" not in blocked
    assert "README.md" not in blocked
    assert "research/trials.csv" in warns


def test_clean_repository_passes(tmp_path: Path):
    root = _clean_repo(tmp_path / "root")
    report = audit_repository(root, use_git=False)
    assert report["ok"] is True, report
    assert report["blocked"] == []
    assert "release-audit" in format_report_text(report)
    parsed = json.loads(report_json(report))
    assert parsed["summary"]["block"] == 0


def test_planted_data_and_big_files_are_blocked(tmp_path: Path):
    root = _clean_repo(tmp_path / "root")
    data = root / "research" / "data_layer" / "output"
    data.mkdir(parents=True)
    (data / "factor.parquet").write_bytes(b"x" * 32)
    big = root / "archive" / "blob.bin"
    big.parent.mkdir(parents=True)
    big.write_bytes(b"\0" * (9 * 1024 * 1024))
    report = audit_repository(root, use_git=False)
    assert report["ok"] is False
    blocked = [str(item["path"]) for item in report["blocked"]]
    assert any(p.endswith("factor.parquet") for p in blocked)
    assert any(p.endswith("blob.bin") for p in blocked)


def test_gitignore_gaps_are_warnings(tmp_path: Path):
    root = _clean_repo(tmp_path / "root")
    (root / ".gitignore").write_text("*.tmp\n", encoding="utf-8")
    report = audit_repository(root, use_git=False)
    assert report["ok"] is True, report
    warnings = " ".join(str(item["rule"]) for item in report["warnings"])
    assert "缺少忽略项" in warnings
    assert "research/data_layer" in warnings


def test_wheel_with_keys_passes_and_model_blocked(tmp_path: Path):
    root = _clean_repo(tmp_path / "root")
    wheel = _wheel(
        tmp_path,
        {
            "quant_system/__init__.py": b"VERSION = '0.11.0'\n",
            "quant_system/security/release_keys.json": b'{"keys": []}',
            "prismquant-0.11.0.dist-info/METADATA": b"Name: prismquant\n",
        },
    )
    report = audit_repository(root, wheel=wheel, use_git=False)
    assert report["ok"] is True, report
    assert report["summary"]["wheel_entries"] == 3

    bad_wheel = _wheel(tmp_path, {"quant_system/model.pth": b"weights"})
    report = audit_repository(root, wheel=bad_wheel, use_git=False)
    assert report["ok"] is False
    blocked = [str(item["path"]) for item in report["blocked"]]
    assert any(p.endswith("model.pth") for p in blocked)
