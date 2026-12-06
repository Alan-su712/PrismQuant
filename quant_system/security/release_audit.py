"""发布前脱敏审计：确保公开仓库/wheel 不包含专有数据、训练记录、模型/策略指纹与密钥。

只读扫描，不修改任何文件。可在发布前手动运行，也可接入 CI：

    pquant release-audit --json

规则分两级：
- block：命中即发布阻断（数据文件、模型权重、密钥、私有目录、构建产物入库）；
- warn ：需要人工确认（大文件、trials 明细、.gitignore 覆盖缺口）。
"""

from __future__ import annotations

import json
import re
import subprocess
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

# re-exports restored after lint autofix

BLOCK_EXTENSIONS: dict[str, str] = {
    ".parquet": "列式行情/特征数据（专有数据源）",
    ".feather": "Arrow 数据文件（专有数据源）",
    ".arrow": "Arrow 数据文件（专有数据源）",
    ".duckdb": "DuckDB 富数据仓",
    ".ddb": "DuckDB 富数据仓",
    ".db": "数据库文件（可能含私有账本）",
    ".sqlite": "数据库文件（可能含私有账本）",
    ".h5": "HDF5 数据文件",
    ".hdf5": "HDF5 数据文件",
    ".npy": "NumPy 数组（特征/标签缓存）",
    ".npz": "NumPy 数组（特征/标签缓存）",
    ".pkl": "序列化对象（模型/训练记录）",
    ".pickle": "序列化对象（模型/训练记录）",
    ".joblib": "scikit-learn 模型",
    ".pt": "PyTorch 权重",
    ".pth": "PyTorch 权重",
    ".ckpt": "训练 checkpoint",
    ".onnx": "ONNX 模型",
    ".safetensors": "模型权重",
    ".key": "密钥材料",
    ".pem": "证书/私钥",
    ".p12": "PKCS#12 密钥容器",
    ".pfx": "PKCS#12 密钥容器",
    ".pqkey": "PrismVault 恢复钥",
    ".whl": "构建产物不应入库",
}

BLOCK_PATH_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(^|/)\.runtime/"), "私有运行时目录（账本/状态/密钥）"),
    (re.compile(r"(^|/)\.prismquant/"), "私有 Agent/插件配置目录"),
    (re.compile(r"(^|/)research/data_layer/(output|raw)"), "私有富数据仓输出"),
    (re.compile(r"(^|/)research/results/"), "研究结果/训练记录目录"),
    (re.compile(r"(^|/)dist/"), "构建产物目录"),
    (re.compile(r"(^|/)logs?/(?!\.gitkeep)"), "运行日志"),
    (re.compile(r"(model|strategy)_fingerprint", re.IGNORECASE), "模型/策略指纹"),
    (re.compile(r"training_(data|record|log)", re.IGNORECASE), "训练记录"),
)

WARN_PATH_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"trials\.csv$", re.IGNORECASE), "试验明细（需确认不含特征公式/参数网格）"),
    (re.compile(r"(^|/)screenshots?/", re.IGNORECASE), "截图目录（确认无账户/持仓信息）"),
)

# 数据层输出中已明确作为“公开覆盖证据”随仓库发布的小体积聚合文件（不含行情/参数）；
# 这些文件被 BLOCK_PATH_PATTERNS 命中时降级为 warn，其余私人数据（parquet/duckdb/原始输出）仍 block。
PUBLIC_EVIDENCE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"^research/data_layer/output(_v2)?/"
        r"(coverage_summary(_before_3b)?\.json|spots\.json|flagged_months\.csv|focus_year\.csv)$"
    ),
)

GITIGNORE_EXPECTED: tuple[tuple[str, str], ...] = (
    (".runtime", "私有运行态"),
    ("research/data_layer", "私有数据仓"),
    (".pqkey", "金库恢复钥"),
    (".parquet", "行情/特征数据"),
    (".duckdb", "DuckDB 数据仓"),
)

LARGE_BLOCK_BYTES = 8 * 1024 * 1024
LARGE_WARN_BYTES = 4 * 1024 * 1024
ALLOWED_LARGE_FILES = {"research/trials.csv"}
TRACKED_SECRET_FILES = ("id_rsa", "id_ed25519", ".env", "credentials.json", "secrets.json")


@dataclass(frozen=True)
class AuditFinding:
    severity: str  # block | warn
    path: str
    rule: str

    def as_dict(self) -> dict[str, str]:
        return {"severity": self.severity, "path": self.path, "rule": self.rule}


def _norm(path: str) -> str:
    return str(path).replace("\\", "/").lstrip("./")


def _is_public_evidence(path: str) -> bool:
    return any(pattern.match(path) for pattern in PUBLIC_EVIDENCE_PATTERNS)


def audit_entries(entries: Iterable[tuple[str, int]]) -> list[AuditFinding]:
    """对 (相对路径, 字节数) 列表应用规则。"""
    findings: list[AuditFinding] = []
    for raw_path, size in entries:
        path = _norm(raw_path)
        if not path:
            continue
        suffix = Path(path).suffix.lower()
        if suffix in BLOCK_EXTENSIONS:
            findings.append(AuditFinding("block", path, f"禁止入库的文件类型 {suffix}：{BLOCK_EXTENSIONS[suffix]}"))
        for pattern, rule in BLOCK_PATH_PATTERNS:
            if pattern.search(path):
                if _is_public_evidence(path):
                    findings.append(
                        AuditFinding("warn", path, f"数据层公开覆盖证据白名单（请人工确认不含私有行情/参数）：{rule}")
                    )
                else:
                    findings.append(AuditFinding("block", path, rule))
                break
        name = Path(path).name.lower()
        if name in TRACKED_SECRET_FILES:
            findings.append(AuditFinding("block", path, "疑似凭据/私钥文件"))
        if size > LARGE_BLOCK_BYTES and path not in ALLOWED_LARGE_FILES:
            findings.append(AuditFinding("block", path, f"文件过大（{size / 1024 / 1024:.1f} MiB），疑似数据/模型/训练记录"))
        elif size > LARGE_WARN_BYTES and path not in ALLOWED_LARGE_FILES:
            findings.append(AuditFinding("warn", path, f"大文件（{size / 1024 / 1024:.1f} MiB），请确认可公开"))
        for pattern, rule in WARN_PATH_PATTERNS:
            if pattern.search(path):
                findings.append(AuditFinding("warn", path, rule))
                break
    return findings


def _collect_tracked_files(root: Path, *, use_git: bool = True) -> list[tuple[str, int]]:
    if use_git and (root / ".git").exists():
        try:
            proc = subprocess.run(
                ["git", "-C", str(root), "ls-files", "-z"],
                capture_output=True,
                check=True,
                timeout=60,
            )
            names = [n for n in proc.stdout.decode("utf-8", errors="replace").split("\x00") if n]
            entries: list[tuple[str, int]] = []
            for name in names:
                full = root / name
                try:
                    size = full.stat().st_size
                except OSError:
                    size = 0
                entries.append((name, size))
            return entries
        except (OSError, subprocess.SubprocessError):
            pass
    entries = []
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(root).as_posix()
        if rel.startswith((".git/",)):
            continue
        try:
            entries.append((rel, path.stat().st_size))
        except OSError:
            entries.append((rel, 0))
    return entries


def _wheel_entries(wheel_path: Path) -> list[tuple[str, int]]:
    entries: list[tuple[str, int]] = []
    with zipfile.ZipFile(wheel_path) as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            entries.append((info.filename, info.file_size))
    return entries


def _gitignore_gaps(root: Path) -> list[dict[str, str]]:
    path = root / ".gitignore"
    text = ""
    if path.is_file():
        text = path.read_text(encoding="utf-8", errors="replace")
    gaps: list[dict[str, str]] = []
    for needle, label in GITIGNORE_EXPECTED:
        if needle not in text:
            gaps.append({"path": ".gitignore", "rule": f"缺少忽略项 {needle}（{label}）"})
    return gaps


def audit_repository(
    root: str | Path,
    *,
    wheel: str | Path | None = None,
    use_git: bool = True,
) -> dict[str, Any]:
    """审计仓库（及可选 wheel），返回结构化报告。"""
    root_path = Path(root).resolve()
    tracked = _collect_tracked_files(root_path, use_git=use_git)
    findings = audit_entries(tracked)
    wheel_path: Path | None = None
    if wheel:
        wheel_path = Path(wheel).resolve()
    else:
        candidates = sorted((root_path / "dist").glob("*.whl"), key=lambda p: p.stat().st_mtime, reverse=True)
        wheel_path = candidates[0] if candidates else None
    wheel_count = 0
    wheel_bytes = 0
    if wheel_path is not None and wheel_path.is_file():
        try:
            wheel_entries = _wheel_entries(wheel_path)
            wheel_count = len(wheel_entries)
            wheel_bytes = sum(size for _, size in wheel_entries)
            for finding in audit_entries(wheel_entries):
                findings.append(AuditFinding(finding.severity, f"wheel:{finding.path}", finding.rule))
            if not any(_norm(p) == "quant_system/security/release_keys.json" for p, _ in wheel_entries):
                findings.append(
                    AuditFinding("warn", f"wheel:{wheel_path.name}", "wheel 中缺少 security/release_keys.json（发布验签会 fail-closed）")
                )
        except (zipfile.BadZipFile, OSError) as exc:
            findings.append(AuditFinding("warn", f"wheel:{wheel_path.name}", f"wheel 读取失败：{exc}"))
    for gap in _gitignore_gaps(root_path):
        findings.append(AuditFinding("warn", gap["path"], gap["rule"]))
    blocks = [f for f in findings if f.severity == "block"]
    warns = [f for f in findings if f.severity == "warn"]
    return {
        "ok": not blocks,
        "root": str(root_path),
        "wheel": str(wheel_path) if wheel_path else "",
        "summary": {
            "tracked_files": len(tracked),
            "tracked_bytes": sum(size for _, size in tracked),
            "wheel_entries": wheel_count,
            "wheel_bytes": wheel_bytes,
            "block": len(blocks),
            "warn": len(warns),
        },
        "blocked": [f.as_dict() for f in blocks],
        "warnings": [f.as_dict() for f in warns],
    }


def format_report_text(report: dict[str, Any]) -> str:
    lines = ["PrismQuant 发布前脱敏审计 (release-audit)"]
    summary = report.get("summary", {})
    lines.append(
        f"  仓库: {report.get('root', '')}  跟踪文件 {summary.get('tracked_files', 0)} 个"
        f"（{summary.get('tracked_bytes', 0) / 1024 / 1024:.1f} MiB）"
    )
    if report.get("wheel"):
        lines.append(
            f"  wheel: {report['wheel']}  {summary.get('wheel_entries', 0)} 条目"
            f"（{summary.get('wheel_bytes', 0) / 1024 / 1024:.1f} MiB）"
        )
    else:
        lines.append("  wheel: 未找到（跳过 wheel 审计）")
    for item in report.get("blocked", []):
        lines.append(f"  [BLOCK] {item['path']}: {item['rule']}")
    for item in report.get("warnings", []):
        lines.append(f"  [WARN ] {item['path']}: {item['rule']}")
    if report.get("ok"):
        lines.append("  结论: 通过（无 block 项）")
    else:
        lines.append(f"  结论: 阻断（{len(report.get('blocked', []))} 个 block 项）")
    return "\n".join(lines)


def report_json(report: dict[str, Any]) -> str:
    return json.dumps(report, ensure_ascii=False, indent=2)
