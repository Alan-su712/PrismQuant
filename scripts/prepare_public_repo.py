#!/usr/bin/env python3
"""Seed a clean, public PrismQuant repository from the tracked HEAD tree.

The working checkout routinely contains private research data, sealed caches,
model weights and other ignored/untracked artifacts.  This tool therefore never
copies the working tree: it exports *only* the files tracked by ``git HEAD``
(via ``git archive``), drops the private-path patterns listed in
``EXCLUDE_PATTERNS`` and initialises a fresh git repository in the target
directory with one initial commit.

仅导出与已批准版本逐字匹配的科研证据。

Usage
-----
    python scripts/prepare_public_repo.py ../PrismQuant-public
    python scripts/prepare_public_repo.py --target ../PrismQuant-public --dry-run --json
    python scripts/prepare_public_repo.py ../PrismQuant-public --force

Safety
------
* ``--source`` defaults to the git top-level of the current directory;
  only HEAD content is exported, never the working tree or ``.git``.
* The target may not live inside the source working tree (and vice versa).
* A non-empty target requires ``--force``.
* A dirty source worktree requires ``--allow-dirty``.
* ``--dry-run`` writes nothing and only reports the plan.

The JSON summary printed with ``--json`` is::

    {
      "ok": true,
      "target": "D:/releases/PrismQuant-public",
      "files": 635,
      "excluded": 12,
      "version": "0.10.0",
      "commit": "<new initial commit sha>"
    }

``files`` and ``excluded`` are counts of tracked paths that were exported /
skipped by the exclusion patterns.  Exit code 0 on success, 1 on refusal.
"""

from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import os
import posixpath
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tomllib
from collections.abc import Mapping, Sequence
from pathlib import Path, PurePosixPath
from typing import Any

DEFAULT_AUTHOR_NAME = "PrismQuant Public Release"
DEFAULT_AUTHOR_EMAIL = "release@prismquant.invalid"

# Private / internal / untracked-risk paths that must never reach the public seed.
# Matched against POSIX-style repository-relative paths.
EXCLUDE_PATTERNS: tuple[str, ...] = (
    "research/*",
    "reports/*",
    "docs/research/*",
    "*.csv",
    ".runtime/*",
    ".memsearch/*",
    "data_clean/*",
    "holdout/*",
    "archive/*",
    "dist/*",
    "models/*",
    "docs/ORG_SETUP.md",
    "docs/LAUNCH_PLAYBOOK.md",
    "docs/PUBLIC_README_DRAFT.md",
    ".env",
    ".env.*",
    "*.parquet",
    "*.duckdb",
    "*.duckdb.wal",
    "*.pqkey",
    "*.pem",
    "*.key",
    "*.sqlite",
    "*.db",
    "*.log",
)

# Public source files explicitly kept even when their parent directory is excluded:
# dynamic_universe.py imports ``research.data_layer.guard.ensure_parquet_max`` at runtime.
KEEP_PATTERNS: tuple[str, ...] = (
    "research/data_layer/__init__.py",
    "research/data_layer/guard.py",
)

# Git environment variables that would redirect commands away from the repo
# passed via ``cwd``; they must never leak into the source or target commands.
_GIT_ENV_KEYS_TO_STRIP: tuple[str, ...] = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_NAMESPACE",
)


class SeedError(RuntimeError):
    """A refusal or failure that should be reported without a traceback."""


def _git_env() -> dict[str, str]:
    """Return a clean environment for local git invocations."""
    env = os.environ.copy()
    for key in _GIT_ENV_KEYS_TO_STRIP:
        env.pop(key, None)
    env.setdefault("GIT_TERMINAL_PROMPT", "0")
    return env


def _commit_env() -> dict[str, str]:
    """Add deterministic author/committer defaults for the seed commit."""
    env = _git_env()
    author_name = (env.get("GIT_AUTHOR_NAME") or "").strip() or DEFAULT_AUTHOR_NAME
    author_email = (env.get("GIT_AUTHOR_EMAIL") or "").strip() or DEFAULT_AUTHOR_EMAIL
    env["GIT_AUTHOR_NAME"] = author_name
    env["GIT_AUTHOR_EMAIL"] = author_email
    env["GIT_COMMITTER_NAME"] = (env.get("GIT_COMMITTER_NAME") or "").strip() or author_name
    env["GIT_COMMITTER_EMAIL"] = (env.get("GIT_COMMITTER_EMAIL") or "").strip() or author_email
    return env


def _run_git(
    args: Sequence[str],
    cwd: Path,
    *,
    check: bool = True,
    env: Mapping[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    merged_env = dict(env) if env is not None else _git_env()
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=merged_env,
        )
    except FileNotFoundError as exc:  # pragma: no cover - environment failure
        raise SeedError("git executable not found on PATH") from exc
    if check and proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip() or "(no output)"
        raise SeedError(f"git {' '.join(args)} failed with exit code {proc.returncode}: {detail}")
    return proc


def _normalize_rel(raw: str) -> str:
    value = raw.replace("\\", "/")
    while value.startswith("./"):
        value = value[2:]
    return value


def _is_excluded(rel: str) -> bool:
    if rel == ".git" or rel.startswith(".git/"):
        return True
    if any(fnmatch.fnmatchcase(rel, pattern) for pattern in KEEP_PATTERNS):
        return False
    return any(fnmatch.fnmatchcase(rel, pattern) for pattern in EXCLUDE_PATTERNS)


def _resolve_source(raw: str | None) -> Path:
    candidate = Path(raw or ".").expanduser().resolve()
    if not candidate.exists():
        raise SeedError(f"source directory does not exist: {candidate}")
    if not candidate.is_dir():
        raise SeedError(f"source is not a directory: {candidate}")
    proc = _run_git(["rev-parse", "--show-toplevel"], candidate, check=False)
    if proc.returncode != 0:
        raise SeedError(f"source is not inside a git worktree: {candidate}")
    top = proc.stdout.strip()
    if not top:
        raise SeedError(f"could not determine the git top-level for: {candidate}")
    return Path(top).resolve()


def _read_version(source: Path) -> str:
    pyproject = source / "pyproject.toml"
    try:
        data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise SeedError(f"missing {pyproject}; cannot determine the public release version") from exc
    except (OSError, UnicodeDecodeError) as exc:
        raise SeedError(f"cannot read {pyproject}: {exc}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise SeedError(f"invalid TOML in {pyproject}: {exc}") from exc
    project = data.get("project")
    version = str(project.get("version") or "").strip() if isinstance(project, dict) else ""
    if not version:
        raise SeedError(f"{pyproject} has no [project].version")
    return version


def _require_head(source: Path) -> str:
    proc = _run_git(["rev-parse", "--verify", "HEAD"], source, check=False)
    sha = proc.stdout.strip() if proc.returncode == 0 else ""
    if not sha:
        raise SeedError(f"source repository has no HEAD commit: {source}")
    return sha


def _ensure_clean(source: Path) -> None:
    proc = _run_git(["status", "--porcelain"], source)
    changes = [line for line in proc.stdout.splitlines() if line.strip()]
    if changes:
        first = changes[0].strip()
        raise SeedError(
            f"source worktree is not clean ({len(changes)} changed path(s)); "
            f"commit/stash them first or pass --allow-dirty. First change: {first}"
        )


def _tracked_files(source: Path) -> list[str]:
    env = _git_env()
    try:
        proc = subprocess.run(
            ["git", "ls-tree", "-r", "-z", "--name-only", "HEAD"],
            cwd=str(source),
            capture_output=True,
            env=env,
        )
    except FileNotFoundError as exc:  # pragma: no cover - environment failure
        raise SeedError("git executable not found on PATH") from exc
    if proc.returncode != 0:
        detail = proc.stderr.decode("utf-8", "replace").strip() or "(no output)"
        raise SeedError(f"git ls-tree failed with exit code {proc.returncode}: {detail}")
    names = proc.stdout.decode("utf-8", "replace").split("\0")
    return [_normalize_rel(name) for name in names if name]


def _check_target(source: Path, target: Path) -> None:
    if target.is_symlink():
        raise SeedError(f"refusing target that is a symlink: {target}")
    if target.exists() and not target.is_dir():
        raise SeedError(f"refusing target that is not a directory: {target}")
    if target == Path(target.anchor):
        raise SeedError(f"refusing to use a filesystem root as target: {target}")
    try:
        target.relative_to(source)
    except ValueError:
        pass
    else:
        raise SeedError(f"refusing target inside the source working tree: {target} (source: {source})")
    try:
        source.relative_to(target)
    except ValueError:
        pass
    else:
        raise SeedError(f"refusing target that contains the source working tree: {target} (source: {source})")


def _target_is_empty(target: Path) -> bool:
    if not target.exists():
        return True
    if target.is_symlink() or not target.is_dir():
        raise SeedError(f"refusing target that is not a plain directory: {target}")
    try:
        return next(target.iterdir(), None) is None
    except OSError as exc:
        raise SeedError(f"cannot inspect target directory {target}: {exc}") from exc


def _rmtree_onerror(func: Any, path: str, exc_info: Any) -> None:
    """Retry a failing rmtree step after granting write access.

    Git pack files are read-only on Windows, so a plain ``rmtree`` of an
    existing seed (``--force``) fails with ``WinError 5``; make the failing
    path writable and let ``shutil`` retry the exact operation.
    """
    del exc_info
    try:
        os.chmod(path, 0o700)
    except OSError:  # pragma: no cover - retry below still surfaces the error
        pass
    func(path)


def _clear_directory(target: Path) -> None:
    if not target.exists():
        target.mkdir(parents=True, exist_ok=True)
        return
    for child in list(target.iterdir()):
        try:
            if child.is_dir() and not child.is_symlink():
                shutil.rmtree(child, onerror=_rmtree_onerror)
            else:
                try:
                    child.unlink()
                except PermissionError:
                    os.chmod(child, 0o700)
                    child.unlink()
        except OSError as exc:
            raise SeedError(f"cannot replace target contents ({child}): {exc}") from exc


def _validate_member_name(raw: str) -> str:
    name = raw.replace("\\", "/")
    if not name or name.startswith("/"):
        raise SeedError(f"unsafe path in git archive: {raw!r}")
    pure = PurePosixPath(name)
    if pure.is_absolute() or any(part in ("..", "") for part in pure.parts):
        raise SeedError(f"unsafe path in git archive: {raw!r}")
    if ":" in pure.parts[0]:
        raise SeedError(f"unsafe drive-qualified path in git archive: {raw!r}")
    return pure.as_posix()


def _validate_symlink_target(rel: str, linkname: str) -> None:
    link = linkname.replace("\\", "/")
    if not link or link.startswith("/") or PurePosixPath(link).is_absolute():
        raise SeedError(f"unsafe symlink target for {rel!r}: {linkname!r}")
    joined = posixpath.normpath(posixpath.join(posixpath.dirname(rel), link))
    if joined == ".." or joined.startswith("../"):
        raise SeedError(f"symlink {rel!r} escapes the repository: {linkname!r}")


def _write_regular_member(archive: tarfile.TarFile, member: tarfile.TarInfo, target: Path, rel: str) -> None:
    dest = target.joinpath(*PurePosixPath(rel).parts)
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        source_fh = archive.extractfile(member)
        if source_fh is None:
            raise SeedError(f"git archive has no content for {rel!r}")
        with source_fh, open(dest, "wb") as out_fh:
            shutil.copyfileobj(source_fh, out_fh)
        try:
            dest.chmod(0o755 if member.mode & 0o111 else 0o644)
        except OSError:  # pragma: no cover - chmod is best-effort on Windows
            pass
    except OSError as exc:
        raise SeedError(f"cannot write exported file {rel!r}: {exc}") from exc


def _extract_head(source: Path, target: Path, excluded: Sequence[str]) -> list[str]:
    """Export every non-excluded tracked file from HEAD into ``target``."""
    excluded_set = set(excluded)
    written: list[str] = []
    symlinks: list[tuple[str, str]] = []
    with tempfile.TemporaryFile(mode="w+b") as archive_file:
        try:
            proc = subprocess.run(
                ["git", "archive", "--format=tar", "HEAD"],
                cwd=str(source),
                stdout=archive_file,
                stderr=subprocess.PIPE,
                env=_git_env(),
            )
        except FileNotFoundError as exc:  # pragma: no cover - environment failure
            raise SeedError("git executable not found on PATH") from exc
        if proc.returncode != 0:
            detail = proc.stderr.decode("utf-8", "replace").strip() or "(no output)"
            raise SeedError(f"git archive failed with exit code {proc.returncode}: {detail}")
        archive_file.seek(0)
        try:
            with tarfile.open(fileobj=archive_file, mode="r:") as archive:
                for member in archive:
                    rel = _validate_member_name(member.name)
                    if member.isdir():
                        continue
                    if rel in excluded_set or rel == ".git" or rel.startswith(".git/"):
                        continue
                    if member.issym():
                        _validate_symlink_target(rel, member.linkname)
                        symlinks.append((rel, member.linkname))
                        written.append(rel)
                        continue
                    if not member.isfile():
                        raise SeedError(
                            f"unsupported git archive member type for {rel!r}; "
                            "only regular files and symlinks can be seeded"
                        )
                    _write_regular_member(archive, member, target, rel)
                    written.append(rel)
        except tarfile.TarError as exc:
            raise SeedError(f"cannot read the git archive: {exc}") from exc
        # Create symlinks only after regular files, so no write can traverse
        # a symlink produced by an earlier archive member.
        for rel, linkname in symlinks:
            dest = target.joinpath(*PurePosixPath(rel).parts)
            try:
                dest.parent.mkdir(parents=True, exist_ok=True)
                os.symlink(linkname, dest)
            except OSError as exc:
                raise SeedError(f"cannot create exported symlink {rel!r}: {exc}") from exc
    return written


def run(args: argparse.Namespace) -> dict[str, Any]:
    source = _resolve_source(args.source)
    target_arg = args.target_option or args.target
    if not target_arg:
        raise SeedError("a target directory is required (pass it positionally or with --target)")
    target = Path(target_arg).expanduser().resolve()
    _check_target(source, target)

    version = _read_version(source)
    _require_head(source)
    if not args.allow_dirty:
        _ensure_clean(source)

    tracked = _tracked_files(source)
    manifest = Path(__file__).resolve().parents[1] / "quant_system/security/public_evidence.json"
    approved = json.loads(manifest.read_text(encoding="utf-8"))
    excluded = []
    for rel in tracked:
        if rel in approved:
            data = subprocess.check_output(["git", "show", "HEAD:" + rel], cwd=source, env=_git_env())
            if hashlib.sha256(data.replace(b"\r\n", b"\n")).hexdigest() != approved[rel]:
                raise SeedError("科研证据发生变化，禁止导出")
        elif _is_excluded(rel):
            excluded.append(rel)
    kept = set(tracked) - set(excluded)
    if not kept:
        raise SeedError("HEAD has no files to seed after applying the exclusion patterns")

    if not args.force and not _target_is_empty(target):
        raise SeedError(f"target directory is not empty: {target}; pass --force to replace it")

    summary: dict[str, Any] = {
        "ok": True,
        "target": str(target),
        "files": len(kept),
        "excluded": len(excluded),
        "version": version,
        "commit": None,
    }
    if args.dry_run:
        return summary

    if args.force:
        _clear_directory(target)
    target.mkdir(parents=True, exist_ok=True)

    written = _extract_head(source, target, excluded)
    missing = sorted(set(kept) - set(written))
    if missing:
        shown = ", ".join(missing[:5])
        raise SeedError(
            f"git archive omitted {len(missing)} tracked path(s) from HEAD "
            f"(export-ignore attributes?): {shown}"
        )
    summary["files"] = len(written)

    commit_env = _commit_env()
    _run_git(["-c", "init.defaultBranch=main", "init", "--quiet"], target, env=commit_env)
    _run_git(["-c", "core.autocrlf=false", "add", "--all", "--force"], target, env=commit_env)
    _run_git(
        ["-c", "commit.gpgsign=false", "commit", "--quiet", "--no-verify", "-m", f"chore: public release seed (v{version})"],
        target,
        env=commit_env,
    )
    summary["commit"] = _run_git(["rev-parse", "HEAD"], target, env=commit_env).stdout.strip()
    return summary


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Seed a clean public git repository from the tracked HEAD tree.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  python scripts/prepare_public_repo.py ../PrismQuant-public --dry-run --json\n"
            "  python scripts/prepare_public_repo.py ../PrismQuant-public\n"
            "  python scripts/prepare_public_repo.py ../PrismQuant-public --force\n"
        ),
    )
    parser.add_argument(
        "target",
        nargs="?",
        help="directory to create as the fresh public repository (may also be passed as --target)",
    )
    parser.add_argument(
        "--target",
        dest="target_option",
        default=None,
        help="directory to create as the fresh public repository",
    )
    parser.add_argument(
        "--source",
        default=None,
        help="source git checkout (default: git top-level of the current directory)",
    )
    parser.add_argument("--force", action="store_true", help="replace a non-empty target directory")
    parser.add_argument(
        "--allow-dirty",
        action="store_true",
        help="allow seeding when the source worktree is dirty (HEAD is still the only input)",
    )
    parser.add_argument("--dry-run", action="store_true", help="print the plan and write nothing")
    parser.add_argument("--json", action="store_true", help="print the machine-readable JSON summary")
    return parser


def _print_human(summary: Mapping[str, Any], *, dry_run: bool) -> None:
    prefix = "[dry-run] " if dry_run else ""
    print(f"{prefix}public repo seed -> {summary['target']}")
    print(f"  version:  v{summary['version']}")
    print(f"  files:    {summary['files']} tracked file(s)")
    print(f"  excluded: {summary['excluded']} tracked path(s) matched private patterns")
    if dry_run:
        print("  commit:   <not created: dry run>")
    else:
        print(f"  commit:   {summary['commit']}")


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(list(argv) if argv is not None else None)
    try:
        summary = run(args)
    except SeedError as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=2))
        else:
            print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        _print_human(summary, dry_run=args.dry_run)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
