"""Hermetic tests for ``scripts/prepare_public_repo.py``.

Every test builds a throwaway git repository under ``tmp_path`` and invokes the
seeder through ``subprocess`` from that directory.  No network access and no
dependency on the real PrismQuant checkout (only the script path is reused).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "prepare_public_repo.py"
COMMIT_SUBJECT = "chore: public release seed (v0.10.0)"

AUTHOR_ENV = {
    "GIT_AUTHOR_NAME": "PrismQuant Test Author",
    "GIT_AUTHOR_EMAIL": "test-author@prismquant.invalid",
    "GIT_COMMITTER_NAME": "PrismQuant Test Committer",
    "GIT_COMMITTER_EMAIL": "test-committer@prismquant.invalid",
}

SOURCE_FILES = {
    "pyproject.toml": '[project]\nname = "prismquant-test"\nversion = "0.10.0"\n',
    "README.md": "# PrismQuant test fixture\n",
    "research/private_trials.csv": "trial,sharpe\n001,1.42\n",
    # Must be dropped: private data, recursively matched by research/data_layer/*.
    "research/data_layer/x.parquet": "PAR1 private parquet payload\n",
    "research/data_layer/raw/notes.csv": "private,data\n",
    # Must be dropped: model weights.
    "models/release.pt": "private model weights\n",
}


def _git_env(tmp_path: Path) -> dict[str, str]:
    """Deterministic git environment: no system/global config, no inherited repo."""
    env = os.environ.copy()
    for key in (
        "GIT_DIR",
        "GIT_WORK_TREE",
        "GIT_INDEX_FILE",
        "GIT_OBJECT_DIRECTORY",
        "GIT_ALTERNATE_OBJECT_DIRECTORIES",
        "GIT_NAMESPACE",
    ):
        env.pop(key, None)
    env.update(AUTHOR_ENV)
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_TERMINAL_PROMPT"] = "0"
    empty_config = tmp_path / "gitconfig-empty"
    empty_config.write_text("", encoding="utf-8")
    env["GIT_CONFIG_GLOBAL"] = str(empty_config)
    return env


def _git(repo: Path, env: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )


@pytest.fixture()
def source_repo(tmp_path: Path) -> dict[str, object]:
    """A tiny committed git repo containing both public and private tracked files."""
    repo = tmp_path / "source-repo"
    for rel, content in SOURCE_FILES.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    env = _git_env(tmp_path)
    assert _git(repo, env, "init", "--quiet").returncode == 0
    assert _git(repo, env, "add", "-A").returncode == 0
    commit = _git(repo, env, "commit", "--quiet", "-m", "fixture: initial import")
    assert commit.returncode == 0, commit.stderr

    # Marker proving the source .git directory is never copied into the seed.
    (repo / ".git" / "COPIED_MARKER").write_text("must not leak\n", encoding="utf-8")
    return {"repo": repo, "env": env}


def _run_seed(
    source: Path,
    env: dict[str, str],
    target: Path,
    *extra: str,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--source", str(source), "--target", str(target), *extra],
        cwd=source,
        env={**env, "PYTHONIOENCODING": "utf-8"},
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )


def test_seed_exports_tracked_files_and_excludes_private_paths(
    tmp_path: Path, source_repo: dict[str, object]
) -> None:
    source = source_repo["repo"]
    env = source_repo["env"]
    target = tmp_path / "public-repo"

    result = _run_seed(source, env, target, "--json")  # type: ignore[arg-type]
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)

    assert payload["ok"] is True
    assert Path(payload["target"]) == target.resolve()
    assert payload["version"] == "0.10.0"
    assert payload["files"] == 2
    assert payload["excluded"] == 4
    assert isinstance(payload["commit"], str) and len(payload["commit"]) == 40

    # 即使误跟踪实验明细也不得导出。
    assert not (target / "research" / "private_trials.csv").exists()
    assert not list(target.rglob("*.parquet"))
    assert not (target / "research" / "data_layer").exists()
    assert not (target / "models").exists()

    # The source .git directory is never copied; target .git is freshly initialised.
    assert (source / ".git" / "COPIED_MARKER").is_file()
    assert not (target / ".git" / "COPIED_MARKER").exists()

    head = _git(target, env, "rev-parse", "HEAD")  # type: ignore[arg-type]
    assert head.returncode == 0
    assert head.stdout.strip() == payload["commit"]
    log = _git(target, env, "log", "-1", "--format=%s")  # type: ignore[arg-type]
    assert log.stdout.strip() == COMMIT_SUBJECT
    status = _git(target, env, "status", "--porcelain")  # type: ignore[arg-type]
    assert status.stdout.strip() == ""


def test_second_seed_refuses_non_empty_target_without_force(
    tmp_path: Path, source_repo: dict[str, object]
) -> None:
    source = source_repo["repo"]
    env = source_repo["env"]
    target = tmp_path / "public-repo"

    first = _run_seed(source, env, target, "--json")  # type: ignore[arg-type]
    assert first.returncode == 0, first.stderr
    first_commit = json.loads(first.stdout)["commit"]

    second = _run_seed(source, env, target, "--json")  # type: ignore[arg-type]
    assert second.returncode != 0
    payload = json.loads(second.stdout)
    assert payload["ok"] is False
    assert "--force" in payload["error"]

    # Nothing was overwritten by the refused run.
    assert _git(target, env, "rev-parse", "HEAD").stdout.strip() == first_commit  # type: ignore[arg-type]


def test_dry_run_reports_plan_and_writes_nothing(tmp_path: Path, source_repo: dict[str, object]) -> None:
    source = source_repo["repo"]
    env = source_repo["env"]
    target = tmp_path / "dry-run-public"

    result = _run_seed(source, env, target, "--dry-run", "--json")  # type: ignore[arg-type]
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)

    assert payload["ok"] is True
    assert payload["files"] == 2
    assert payload["excluded"] == 4
    assert payload["commit"] is None
    assert not target.exists()
    assert _git(source, env, "status", "--porcelain").stdout.strip() == ""  # type: ignore[arg-type]


def test_force_replaces_existing_target(tmp_path: Path, source_repo: dict[str, object]) -> None:
    source = source_repo["repo"]
    env = source_repo["env"]
    target = tmp_path / "public-repo"

    first = _run_seed(source, env, target, "--json")  # type: ignore[arg-type]
    assert first.returncode == 0, first.stderr
    (target / "PRIVATE_TO_BE_WIPED.txt").write_text("stale\n", encoding="utf-8")

    forced = _run_seed(source, env, target, "--force", "--json")  # type: ignore[arg-type]
    assert forced.returncode == 0, forced.stderr
    payload = json.loads(forced.stdout)
    assert payload["ok"] is True
    assert not (target / "PRIVATE_TO_BE_WIPED.txt").exists()
    assert not (target / "research" / "private_trials.csv").exists()
    assert _git(target, env, "status", "--porcelain").stdout.strip() == ""  # type: ignore[arg-type]


def test_dirty_source_requires_allow_dirty(tmp_path: Path, source_repo: dict[str, object]) -> None:
    source = source_repo["repo"]
    env = source_repo["env"]
    (source / "README.md").write_text("# uncommitted local edit\n", encoding="utf-8")

    refused_target = tmp_path / "refused"
    refused = _run_seed(source, env, refused_target, "--json")  # type: ignore[arg-type]
    assert refused.returncode != 0
    refused_payload = json.loads(refused.stdout)
    assert refused_payload["ok"] is False
    assert "--allow-dirty" in refused_payload["error"]
    assert not refused_target.exists()

    allowed_target = tmp_path / "allowed"
    allowed = _run_seed(source, env, allowed_target, "--allow-dirty", "--json")  # type: ignore[arg-type]
    assert allowed.returncode == 0, allowed.stderr
    # HEAD is the only input: the uncommitted edit must not leak into the seed.
    assert (allowed_target / "README.md").read_text(encoding="utf-8") == SOURCE_FILES["README.md"]


def test_refuses_target_inside_source_worktree(tmp_path: Path, source_repo: dict[str, object]) -> None:
    source = source_repo["repo"]
    env = source_repo["env"]
    target = source / "public-export"

    result = _run_seed(source, env, target, "--json")  # type: ignore[arg-type]
    assert result.returncode != 0
    payload = json.loads(result.stdout)
    assert payload["ok"] is False
    assert "working tree" in payload["error"]
    assert not target.exists()


def test_force_creates_missing_target_directory(tmp_path: Path, source_repo: dict[str, object]) -> None:
    source = source_repo["repo"]
    env = source_repo["env"]
    target = tmp_path / "fresh-parent" / "public-repo"

    result = _run_seed(source, env, target, "--force", "--json")  # type: ignore[arg-type]
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["ok"] is True
    assert (target / "README.md").is_file()
    assert not (target / "research" / "data_layer").exists()


def test_keeps_guard_py_and_drops_internal_org_docs(tmp_path: Path, source_repo: dict[str, object]) -> None:
    """公开导出必须保留 research/data_layer/guard.py，同时排除内部筹备文档与 .env。"""
    source = source_repo["repo"]
    env = source_repo["env"]
    extra_files = {
        "research/data_layer/__init__.py": "",
        "research/data_layer/guard.py": "def ensure_parquet_max(*a, **kw): pass\n",
        "docs/ORG_SETUP.md": "# internal org checklist\n",
        "docs/LAUNCH_PLAYBOOK.md": "# internal launch playbook\n",
        "docs/PUBLIC_README_DRAFT.md": "# draft\n",
        ".env": "SECRET=123\n",
    }
    for rel, content in extra_files.items():
        p = source / rel  # type: ignore[operator]
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    assert _git(source, env, "add", "-A").returncode == 0  # type: ignore[arg-type]
    assert _git(source, env, "commit", "--quiet", "-m", "add guard and internal docs").returncode == 0  # type: ignore[arg-type]

    target = tmp_path / "public-guard-check"
    result = _run_seed(source, env, target, "--json")  # type: ignore[arg-type]
    assert result.returncode == 0, result.stderr
    assert (target / "research" / "data_layer" / "guard.py").is_file()
    assert (target / "research" / "data_layer" / "__init__.py").is_file()
    assert not (target / "research" / "data_layer" / "x.parquet").exists()
    assert not (target / "docs" / "ORG_SETUP.md").exists()
    assert not (target / "docs" / "LAUNCH_PLAYBOOK.md").exists()
    assert not (target / "docs" / "PUBLIC_README_DRAFT.md").exists()
    assert not (target / ".env").exists()


def test_modified_approved_ledger_blocks_seed(tmp_path: Path, source_repo: dict[str, object]) -> None:
    source = source_repo["repo"]
    env = source_repo["env"]
    (source / "research/trials.csv").write_text("private", encoding="utf-8")
    assert _git(source, env, "add", "-f", "research/trials.csv").returncode == 0
    assert _git(source, env, "commit", "-m", "追加私有试验").returncode == 0
    result = _run_seed(source, env, tmp_path / "target", "--json")
    assert result.returncode == 1
    assert json.loads(result.stdout) == {"ok": False, "error": "科研证据发生变化，禁止导出"}
    assert not (tmp_path / "target").exists()
