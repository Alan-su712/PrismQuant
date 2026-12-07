"""私有仓库 GitHub 自动更新鉴权与安全脱敏回归测试。"""

from __future__ import annotations

import base64
from pathlib import Path

from quant_system.github_updater import _run_git_authenticated, apply_github_update
from quant_system.runtime_config import UserRuntimeConfig, save_runtime_config


def test_run_git_authenticated_injects_extraheader_and_redacts_secret(monkeypatch, tmp_path: Path) -> None:
    captured: dict = {}
    secret_tok = "github_pat_SUPER_SECRET_123456"
    expected_b64 = base64.b64encode(f"x-access-token:{secret_tok}".encode("utf-8")).decode("ascii")

    def _fake_run_git(args, *, cwd=tmp_path, timeout=4.0):
        captured["args"] = list(args)
        return 1, f"echo {secret_tok}", f"fatal auth header {expected_b64} failed for {secret_tok}"

    monkeypatch.setattr("quant_system.github_updater._run_git", _fake_run_git)
    rc, out, err = _run_git_authenticated(["fetch", "https://github.com/Alan-su712/PrismQuant.git", "master"], token=secret_tok, cwd=tmp_path)
    assert rc == 1
    assert any(expected_b64 in a for a in captured["args"])
    # 返回的 stdout / stderr 必须彻底脱敏，绝不泄露明文 Token 或 Base64 头
    assert secret_tok not in out and secret_tok not in err
    assert expected_b64 not in err
    assert "***" in err


def test_apply_github_update_passes_private_token_on_clean_worktree(monkeypatch, tmp_path: Path) -> None:
    cfg_path = tmp_path / "user_config.json"
    st_path = tmp_path / "update_state.json"
    cfg = UserRuntimeConfig(github_update_repo="Alan-su712/PrismQuant", github_update_branch="master")
    save_runtime_config(cfg, cfg_path)

    monkeypatch.setattr(
        "quant_system.github_updater.detect_local_git_info",
        lambda repo_root=tmp_path: {
            "is_git_repo": True,
            "dirty": False,
            "dirty_files_count": 0,
            "branch": "master",
            "head_sha": "aaaaaaa1111111",
            "head_short_sha": "aaaaaaa",
        },
    )
    monkeypatch.setattr("quant_system.github_updater.get_secret", lambda *a, **kw: "github_pat_TEST_PRIVATE_999")

    seen_calls: list[tuple[list[str], str | None]] = []

    def _fake_auth_git(args, *, token=None, cwd=tmp_path, timeout=30.0):
        seen_calls.append((list(args), token))
        return 0, "Already up to date.", ""

    monkeypatch.setattr("quant_system.github_updater._run_git_authenticated", _fake_auth_git)
    res = apply_github_update(config_path=cfg_path, state_path=st_path, repo_root=tmp_path)
    assert res["ok"] is True
    assert len(seen_calls) == 2
    assert seen_calls[0][0][:2] == ["fetch", "https://github.com/Alan-su712/PrismQuant.git"]
    assert seen_calls[1][0][:3] == ["pull", "--ff-only", "https://github.com/Alan-su712/PrismQuant.git"]
    assert seen_calls[0][1] == "github_pat_TEST_PRIVATE_999"
    assert seen_calls[1][1] == "github_pat_TEST_PRIVATE_999"
