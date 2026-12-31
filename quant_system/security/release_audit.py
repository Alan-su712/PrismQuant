"""发布前脱敏审计：确保公开仓库/wheel 不包含专有数据、训练记录、模型/策略指纹与密钥。

只读扫描，不修改任何文件。可在发布前手动运行，也可接入 CI：

    pquant release-audit --json

规则分两级：
- block：命中即发布阻断（数据文件、模型权重、密钥、私有目录、构建产物入库）；
- warn ：需要人工确认（大文件、.gitignore 覆盖缺口）。
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
import tarfile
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
    ".onnx": "ONNX 模型",
    ".safetensors": "模型权重",
    ".key": "密钥材料",
    ".pem": "证书/私钥",
    ".p12": "PKCS#12 密钥容器",
    ".pfx": "PKCS#12 密钥容器",
    ".pqkey": "PrismVault 恢复钥",
    **dict.fromkeys((".zip", ".7z", ".rar", ".tar", ".gz", ".xz", ".bz2", ".zst", ".pqv", ".dpapi", ".sqlite3", ".csv", ".jsonl", ".bin", ".ckpt", ".dill"), "私有数据或未审计封装"),
    ".whl": "构建产物不应入库",
}

BLOCK_PATH_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(^|/)\.runtime/"), "私有运行时目录（账本/状态/密钥）"),
    (re.compile(r"(^|/)\.prismquant/"), "私有 Agent/插件配置目录"),
    (re.compile(r"(^|/)(?:ai_dispatcher_state|ai_evolution_(?:ledger|trial_floor)|asymmetric_evolution_(?:ledger|[0-9a-f]{16})"
                r"|saved_factor_runs|live_candidates|shadow_(?:arena_state|paper_state|paper_ledger|state_generation|review_steps))\.json$"),
     "私有进化状态与试验账本"),
    (re.compile(r"(^|/)(?:ledger|alpha_x_(?:live_)?state|carry_shadow_ledger|futures_live_ledger"
                r"|(?:tradfi|crypto|futures)_paper_ledger|prediction_paper_ledger(?:_[^/]*)?)\.json$"),
     "私有账户与持仓账本"),
    (re.compile(r"(^|/)(?<!views/)(research/(?!falsification_ledger\.json$)|reports/|daily_logs/|models/|checkpoints/|holdout/|data_clean/)"), "私有科研目录"),
    (re.compile(r"(?:model|strategy|factor)[_.-]?fingerprint|training[_.-]?(?:data|record|log)|(?:^|[/_.-])(?:trials?(?!_summary\.json$)|trial_counter|parameter_grid|evolution_lineage|alpha_ablation|generation_value|generation_diagnosis|earned_(?:single|memory|evolution))(?:[\d_.-].*)?\.(?:json|txt|md|yaml|yml)$"), "科研明细或指纹"),
    (re.compile(r"(^|/)dist/"), "构建产物目录"),
    (re.compile(r"(^|/)logs?/(?!\.gitkeep)"), "运行日志"),
)

WARN_PATH_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(^|/)screenshots?/", re.IGNORECASE), "截图目录（确认无账户/持仓信息）"),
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
TRACKED_SECRET_FILES = ("id_rsa", "id_ed25519", ".env", "credentials.json", "secrets.json")


@dataclass(frozen=True)
class AuditFinding:
    severity: str  # block | warn
    path: str
    rule: str

    def as_dict(self) -> dict[str, str]:
        return {"severity": self.severity, "path": self.path, "rule": self.rule}


def _norm(path: str) -> str:
    return str(path).replace("\\", "/").removeprefix("./")


PUBLIC_EVIDENCE = json.loads(Path(__file__).with_name("public_evidence.json").read_text(encoding="utf-8"))


def approved(path: str, data: bytes) -> bool:
    return path in PUBLIC_EVIDENCE and hashlib.sha256(data.replace(b"\r\n", b"\n")).hexdigest() == PUBLIC_EVIDENCE[path]


def private_content(path: str, data: bytes) -> bool:
    """识别改名、复制进文档或藏入汇总文件的研究明细。"""
    if path in PUBLIC_EVIDENCE:
        return not approved(path, data)
    if data.startswith((b"PK\x03\x04", b"\x1f\x8b", b"\x80\x04", b"\x80\x05")):
        return True
    # 终端导出的宽字符文本不能当成普通二进制文件跳过。
    if data.startswith((b"\xff\xfe", b"\xfe\xff", b"\x00\x00\xfe\xff")):
        encoding = "utf-32" if data.startswith((b"\xff\xfe\0\0", b"\0\0\xfe\xff")) else "utf-16"
        try:
            data = data.decode(encoding).encode("utf-8")
        except UnicodeError:
            return True
    data = data.removeprefix(b"\xef\xbb\xbf")
    if b"\0" in data[:4096]:
        return False
    if re.search(rb"(?im)^trial_id,batch_id,|^version https://git-lfs.github.com/spec/", data):
        return True
    if ("是否共用被污染" + "的市值口径,").encode() in data:
        return True
    if re.search(rb'(?i)"(?:model_fingerprint|strategy_fingerprint|parameter_grid|parent_trial_id|training_records)"\s*:\s*"(?:[a-z0-9_-]{12,})"', data):
        return True
    if re.search(rb'(?im)^\s*(?:strategy_fingerprint|model_fingerprint|training_records?|parameter_grid|parent_trial_id)\s*=\s*["\x27][a-z0-9_-]{12,}', data):
        return True
    if Path(path).suffix.lower() in {".py", ".js", ".rs", ".cs", ".ps1"} and not data.lstrip().startswith((b"{", b"[")):
        return False
    # 以实际保存的成组字段识别改名后的收据，不因文档单独提到某个术语而拦截。
    fields = {m[1].lower() for m in re.finditer(rb'"([a-zA-Z0-9_]{1,48})"\s*:', data)}
    if any(group <= fields for group in (
        {b"cumulative_trials", b"effective_trials", b"evidence"},
        {b"deployment_id", b"state_generation", b"step_count"},
        {b"positions", b"open_orders", b"cash"},
        {b"positions", b"pending_orders", b"pending_intents"},
        {b"shadow_5m_open", b"shadow_5m_settled"},
    )) or re.search(rb'"shadow-(?:fac-)?[0-9a-f]{8}"\s*:\s*[0-9]', data):
        return True
    return bool(re.search(
        rb"""(?i)(?:^|[\s,{|])["']?(?:(?:model|strategy|code|factor)[_-]?fingerprint|formula|factor_formula|parameter_grid|param_grid|best_params|parent_trial_id|trial_id|parent_genome|mutation_depth|training_records?|training_log|feature_weights|train_loss|panel_sha256|registry_sha256|pending_llm_experiments?|last_data_snapshot_ids)["']?\s*[:=]\s*(?!\s*(?:null|""|''))[\w"'[{.-]""",
        data,
    ))


def audit_entries(entries: Iterable[tuple[str, int]]) -> list[AuditFinding]:
    """对 (相对路径, 字节数) 列表应用规则。"""
    findings: list[AuditFinding] = []
    for raw_path, size in entries:
        path = _norm(raw_path)
        if not path:
            continue
        if path.startswith("/") or ".." in path.split("/"):
            findings.append(AuditFinding("block", path, "路径越界"))
        suffix = Path(path).suffix.lower()
        if suffix in BLOCK_EXTENSIONS:
            findings.append(AuditFinding("block", path, f"禁止入库的文件类型 {suffix}：{BLOCK_EXTENSIONS[suffix]}"))
        for pattern, rule in BLOCK_PATH_PATTERNS:
            if pattern.search(path.lower()):
                findings.append(AuditFinding("block", path, rule))
                break
        name = Path(path).name.lower()
        if name in TRACKED_SECRET_FILES:
            findings.append(AuditFinding("block", path, "疑似凭据/私钥文件"))
        if size > LARGE_BLOCK_BYTES:
            findings.append(AuditFinding("block", path, f"文件过大（{size / 1024 / 1024:.1f} MiB），疑似数据/模型/训练记录"))
        elif size > LARGE_WARN_BYTES:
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
    with zipfile.ZipFile(wheel_path) as zf:
        return [(i.filename, i.file_size) for i in zf.infolist() if not i.is_dir()]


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
    findings = []
    for name, size in tracked:
        path = root_path / name
        if path.is_symlink() or size > LARGE_BLOCK_BYTES:
            findings.append(AuditFinding("block", name, "链接或超大文件"))
            continue
        data = path.read_bytes()
        if approved(name, data):
            continue
        findings.extend(audit_entries([(name, size)]))
        if private_content(name, data):
            findings.append(AuditFinding("block", name, "链接或私有科研内容"))
    wheel_path: Path | None = None
    if wheel:
        wheel_path = Path(wheel).resolve()
    else:
        candidates = sorted((root_path / "dist").glob("*.whl"), key=lambda p: p.stat().st_mtime, reverse=True)
        wheel_path = candidates[0] if candidates else None
    wheel_count = 0
    wheel_bytes = 0
    if wheel_path is not None:
        try:
            wheel_entries = _wheel_entries(wheel_path)
            wheel_count = len(wheel_entries)
            wheel_bytes = sum(size for _, size in wheel_entries)
            for finding in audit_entries(wheel_entries):
                findings.append(AuditFinding(finding.severity, f"wheel:{finding.path}", finding.rule))
            with zipfile.ZipFile(wheel_path) as archive:
                for entry in archive.infolist():
                    if entry.file_size <= LARGE_BLOCK_BYTES and private_content(entry.filename, archive.read(entry)):
                        findings.append(AuditFinding("block", entry.filename, "安装包含私有科研内容"))
            if not any(_norm(p) == "quant_system/security/release_keys.json" for p, _ in wheel_entries):
                findings.append(
                    AuditFinding("warn", f"wheel:{wheel_path.name}", "wheel 中缺少 security/release_keys.json（发布验签会 fail-closed）")
                )
        except (zipfile.BadZipFile, OSError) as exc:
            findings.append(AuditFinding("block", f"wheel:{wheel_path.name}", f"wheel 读取失败：{exc}"))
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


def check_push(lines: Iterable[str]) -> None:
    """检查待推送历史的每次新增或修改，防止先提交后删除。"""
    def git(*args: str) -> bytes:
        return subprocess.check_output(["git", *args])

    seen = set()
    for line in lines:
        _, tip, _, old = line.split()
        if not tip.strip("0"):
            continue
        if git('cat-file', '-t', tip).strip() == b'tag' and private_content('message', git('cat-file', '-p', tip)):
            raise SystemExit("拒绝推送私有元数据")
        revisions = [tip]
        root = git("rev-list", "--max-parents=0", tip).splitlines()
        if root != [b"a78fba156fc88293440b1ce54c4f8ffe22486dc8"]:
            raise SystemExit("拒绝推送未审计的历史根节点")
        if old.strip("0"):
            revisions.append("^" + old)
        else:
            revisions.append("^2b2b135a6aac6a69bc71e2507caf35f74b2d697f")
        raw = git("log", "--format=", "--raw", "--root", "-m", "--no-renames",
                  "--no-abbrev", "-z", "--diff-filter=AMT", *revisions)
        records = iter(raw.rstrip(b"\0").split(b"\0") if raw else [])
        for header in records:
            name = next(records).decode("utf-8")
            mode, oid = header.split()[1:4:2]
            if name in PUBLIC_EVIDENCE and mode == b"100644" and approved(name, git("cat-file", "blob", oid.decode())):
                continue
            if mode not in (b"100644", b"100755") or any(
                f.severity == "block" for f in audit_entries([(name, 0)])
            ):
                raise SystemExit("拒绝推送私有路径或链接")
            key = (oid, Path(name).suffix)
            if key in seen:
                continue
            seen.add(key)
            if int(git("cat-file", "-s", oid.decode())) > LARGE_BLOCK_BYTES or private_content(
                name, git("cat-file", "blob", oid.decode())
            ):
                raise SystemExit("拒绝推送私有研究内容")
        for message in git("log", "--format=%B", "-z", *revisions).split(b"\0"):
            if private_content("message", message):
                raise SystemExit("拒绝推送私有提交说明")


def check_dist(directory: Path) -> None:
    wheels = list(directory.glob("*.whl"))
    sources = list(directory.glob("*.tar.gz"))
    if len(wheels) != 1 or len(sources) != 1 or not audit_repository(".", wheel=wheels[0])["ok"]:
        raise SystemExit("仓库或安装包审计失败")
    with tarfile.open(sources[0], "r:gz") as archive:
        for member in archive:
            if member.isdir():
                continue
            name = member.name
            if not member.isfile() or any(f.severity == "block" for f in audit_entries([(name, member.size)])):
                raise SystemExit("源码包含私有路径或链接")
            with archive.extractfile(member) as stream:
                if private_content(name, stream.read()):
                    raise SystemExit("源码包含私有内容")


if __name__ == "__main__":
    if sys.argv[1:] == ["--push"]:
        check_push(sys.stdin)
    elif sys.argv[1:] == ["--history"]:
        check_push(["HEAD HEAD refs/heads/master 0"])
    elif sys.argv[1:] == ["--dist"]:
        check_dist(Path("dist"))
    elif sys.argv[1:] == ["--tracked"]:
        result = audit_repository(".")
        tracked = set(subprocess.check_output(["git", "ls-files", "-z"]).decode().split("\0"))
        if not PUBLIC_EVIDENCE.keys() <= tracked:
            raise SystemExit("缺少已授权的公开证据")
        if not result["ok"]:
            print([item["path"] for item in result["blocked"]])
            raise SystemExit("发布阻断")
    else:
        raise SystemExit("必须指定审计范围")
