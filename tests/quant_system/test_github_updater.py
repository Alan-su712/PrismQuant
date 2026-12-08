"""内置 GitHub 项目实时更新引擎、Webhook HMAC 验签、安全快进拉取与设置中心端到端测试。"""

from __future__ import annotations

import hashlib
import hmac
import json
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from quant_system.dashboard.server import create_server
from quant_system.github_updater import (
    apply_github_update,
    check_github_updates,
    get_update_status,
    handle_github_webhook_event,
    is_newer_semver,
    normalize_github_repo,
    verify_github_webhook_signature,
)
from quant_system.runtime_config import UserRuntimeConfig, save_runtime_config
from quant_system.secrets_store import set_secret
from quant_system.settings_service import apply_settings_update


def _newer_release_tag() -> str:
    import prismquant
    from quant_system.github_updater import parse_semver

    parsed = parse_semver(prismquant.__version__)
    assert parsed is not None, f"unparseable version: {prismquant.__version__!r}"
    major, minor, patch = parsed[:3]
    return f"v{major}.{minor}.{patch + 1}"


def _sign_gh(raw: bytes, secret: str) -> str:
    return "sha256=" + hmac.new(secret.encode("utf-8"), raw, hashlib.sha256).hexdigest()


def test_semver_and_repo_normalization():
    assert normalize_github_repo("https://github.com/PrismQuant/PrismQuant.git") == "PrismQuant/PrismQuant"
    assert normalize_github_repo("git@github.com:alice/my-repo.git") == "alice/my-repo"
    assert normalize_github_repo("owner/repo") == "owner/repo"
    assert normalize_github_repo("invalid repo with spaces") == ""

    assert is_newer_semver("v0.11.0", "0.10.0") is True
    assert is_newer_semver("v0.10.1", "0.10.0") is True
    assert is_newer_semver("v0.10.0", "0.10.0") is False
    assert is_newer_semver("v0.9.9", "0.10.0") is False
    assert is_newer_semver("v0.10.0", "0.10.0-beta.1") is True
    assert is_newer_semver("v0.11.0", "0.11.0rc1") is True
    assert is_newer_semver("v0.11.0rc2", "0.11.0rc1") is True
    assert is_newer_semver("v0.11.0rc1", "0.11.0rc1") is False


def test_releases_channel_and_etag_304(tmp_path: Path):
    cfg_p = tmp_path / "user_config.json"
    sec_p = tmp_path / "secrets.enc"
    st_p = tmp_path / "gh_state.json"

    save_runtime_config(
        UserRuntimeConfig(
            github_update_enabled=True,
            github_update_notify=True,
            github_update_channel="releases",
            github_update_repo="acme/prismquant",
        ),
        cfg_p,
    )

    seen_headers: list[dict[str, str]] = []
    tag = _newer_release_tag()

    def mock_http(url: str, headers: dict[str, str], timeout: float) -> tuple[int, dict[str, str], bytes]:
        del timeout
        seen_headers.append(dict(headers))
        assert "/repos/acme/prismquant/releases/latest" in url
        if headers.get("If-None-Match") == '"etag-v11"':
            return 304, {"etag": '"etag-v11"'}, b""
        body = json.dumps({
            "tag_name": tag,
            "name": f"PrismQuant {tag}",
            "body": "- Added 11 trading venues\n- Added GitHub live updater",
            "html_url": f"https://github.com/acme/prismquant/releases/tag/{tag}",
            "published_at": "2026-12-04T00:00:00Z",
        }).encode("utf-8")
        return 200, {"etag": '"etag-v11"'}, body

    res1 = check_github_updates(config_path=cfg_p, secrets_path=sec_p, state_path=st_p, http_get=mock_http)
    assert res1["ok"] is True
    assert res1["update_available"] is True
    assert res1["latest_label"] == tag
    assert res1["source_kind"] == "release"

    # 第二次非 force 请求命中 ETag 304，不重复消耗配额且保留远端最新快照
    res2 = check_github_updates(config_path=cfg_p, secrets_path=sec_p, state_path=st_p, force=False, http_get=mock_http)
    assert res2["ok"] is True
    assert res2.get("cache_hit_304") is True
    assert res2["update_available"] is True
    assert seen_headers[-1].get("If-None-Match") == '"etag-v11"'


def test_commits_channel_with_compare(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    cfg_p = tmp_path / "user_config.json"
    sec_p = tmp_path / "secrets.enc"
    st_p = tmp_path / "gh_state.json"

    save_runtime_config(
        UserRuntimeConfig(
            github_update_enabled=True,
            github_update_channel="commits",
            github_update_repo="acme/prismquant",
            github_update_branch="master",
        ),
        cfg_p,
    )
    monkeypatch.setattr(
        "quant_system.github_updater.detect_local_git_info",
        lambda repo_root=None: {
            "local_version": "0.10.0",
            "is_git_repo": True,
            "head_sha": "1111111aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
            "head_short_sha": "1111111",
            "branch": "master",
            "origin_url": "https://github.com/acme/prismquant.git",
            "inferred_repo": "acme/prismquant",
            "dirty": False,
            "dirty_files_count": 0,
        },
    )

    def mock_http(url: str, headers: dict[str, str], timeout: float) -> tuple[int, dict[str, str], bytes]:
        del headers, timeout
        if "/commits/master" in url:
            body = json.dumps({
                "sha": "2222222bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
                "html_url": "https://github.com/acme/prismquant/commit/2222222",
                "commit": {"message": "feat: add github updater", "committer": {"date": "2026-12-04T02:00:00Z"}},
            }).encode("utf-8")
            return 200, {"etag": '"c1"'}, body
        if "/compare/" in url:
            body = json.dumps({
                "status": "ahead",
                "ahead_by": 2,
                "commits": [
                    {"sha": "aaaaaa1", "commit": {"message": "fix: first"}, "html_url": "https://github.com/acme/prismquant/commit/aaaaaa1"},
                    {"sha": "2222222", "commit": {"message": "feat: add github updater"}, "html_url": "https://github.com/acme/prismquant/commit/2222222"},
                ],
            }).encode("utf-8")
            return 200, {}, body
        return 404, {}, b"{}"

    res = check_github_updates(config_path=cfg_p, secrets_path=sec_p, state_path=st_p, http_get=mock_http)
    assert res["ok"] is True
    assert res["update_available"] is True
    assert res["ahead_by"] == 2
    assert len(res["recent_commits"]) == 2
    assert res["latest_label"] == "master@2222222"


def test_webhook_hmac_verification_and_realtime_events(tmp_path: Path):
    cfg_p = tmp_path / "user_config.json"
    sec_p = tmp_path / "secrets.enc"
    st_p = tmp_path / "gh_state.json"

    # 1) 默认关闭时必须 403 拒绝
    save_runtime_config(UserRuntimeConfig(github_webhook_enabled=False, github_update_repo="acme/prismquant"), cfg_p)
    set_secret("github_webhook_secret", "super-secret-wh", path=sec_p)
    raw_ping = json.dumps({"zen": "Keep it logically awesome."}).encode("utf-8")
    code, res = handle_github_webhook_event(
        raw_body=raw_ping,
        event_type="ping",
        signature_header=_sign_gh(raw_ping, "super-secret-wh"),
        config_path=cfg_p,
        secrets_path=sec_p,
        state_path=st_p,
    )
    assert code == 403 and res["ok"] is False

    # 2) 开启后错误签名仍必须 403 拒绝
    save_runtime_config(UserRuntimeConfig(github_webhook_enabled=True, github_update_repo="acme/prismquant"), cfg_p)
    assert verify_github_webhook_signature(raw_ping, "sha256=deadbeef", "super-secret-wh") is False
    code_bad, _ = handle_github_webhook_event(
        raw_body=raw_ping,
        event_type="ping",
        signature_header="sha256=deadbeef",
        config_path=cfg_p,
        secrets_path=sec_p,
        state_path=st_p,
    )
    assert code_bad == 403

    # 3) 合法签名 release 事件实时刷新状态
    rel_payload = json.dumps({
        "action": "published",
        "repository": {"full_name": "acme/prismquant"},
        "release": {
            "tag_name": "v99.0.0",
            "name": "v99.0.0 Live Release",
            "body": "Instant webhook push!",
            "html_url": "https://github.com/acme/prismquant/releases/tag/v99.0.0",
            "published_at": "2026-12-04T04:00:00Z",
        },
    }).encode("utf-8")
    code_ok, res_ok = handle_github_webhook_event(
        raw_body=rel_payload,
        event_type="release",
        signature_header=_sign_gh(rel_payload, "super-secret-wh"),
        config_path=cfg_p,
        secrets_path=sec_p,
        state_path=st_p,
    )
    assert code_ok == 200 and res_ok["ok"] is True and res_ok["updated"] is True
    st = get_update_status(config_path=cfg_p, secrets_path=sec_p, state_path=st_p)
    assert st["update_available"] is True
    assert st["latest_label"] == "v99.0.0"
    assert st["last_webhook_event"] == "release"


def test_apply_update_safety_guards(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    cfg_p = tmp_path / "user_config.json"
    sec_p = tmp_path / "secrets.enc"
    st_p = tmp_path / "gh_state.json"

    # 门禁 1：实盘模式硬拦截
    save_runtime_config(UserRuntimeConfig(execution_mode="live", github_update_repo="acme/prismquant"), cfg_p)
    r_live = apply_github_update(config_path=cfg_p, secrets_path=sec_p, state_path=st_p)
    assert r_live["ok"] is False and r_live["blocked_reason"] == "live_mode_active"

    # 门禁 2：脏工作区保护拒绝覆盖
    save_runtime_config(UserRuntimeConfig(execution_mode="paper", github_update_repo="acme/prismquant"), cfg_p)
    monkeypatch.setattr(
        "quant_system.github_updater.detect_local_git_info",
        lambda repo_root=None: {
            "local_version": "0.10.0",
            "is_git_repo": True,
            "head_sha": "1111111",
            "head_short_sha": "1111111",
            "branch": "master",
            "origin_url": "",
            "inferred_repo": "",
            "dirty": True,
            "dirty_files_count": 3,
        },
    )
    r_dirty = apply_github_update(config_path=cfg_p, secrets_path=sec_p, state_path=st_p)
    assert r_dirty["ok"] is False and r_dirty["blocked_reason"] == "dirty_worktree"


def test_dashboard_http_endpoints_for_github_updates(tmp_path: Path):
    cfg_p = tmp_path / "user_config.json"
    sec_p = tmp_path / "secrets.enc"

    snap = apply_settings_update(
        {
            "config": {
                "github_update_enabled": True,
                "github_update_notify": False,
                "github_update_channel": "commits",
                "github_update_repo": "https://github.com/acme/prismquant.git",
                "github_update_branch": "main",
                "github_update_poll_minutes": 15,
                "github_webhook_enabled": True,
            },
            "secrets": {
                "github_update_token": "ghp_test_token_123456",
                "github_webhook_secret": "whsec_live_987654",
            },
        },
        config_path=cfg_p,
        secrets_path=sec_p,
    )
    assert snap["config"]["github_update_repo"] == "acme/prismquant"
    assert snap["config"]["github_update_notify"] is False
    assert snap["github_update_credentials"]["token"]["configured"] is True
    assert snap["github_update_credentials"]["webhook_secret"]["configured"] is True

    srv = create_server(
        "127.0.0.1",
        0,
        runtime_config_path=cfg_p,
        secrets_path=sec_p,
        enable_background_feeds=False,
    )
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    port = srv.server_port
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        # 1) GET /api/system/update-status
        with opener.open(f"http://127.0.0.1:{port}/api/system/update-status", timeout=5) as r:
            d = json.loads(r.read().decode("utf-8"))
            assert d["ok"] is True
            assert d["repo"] == "acme/prismquant"
            assert d["notify_enabled"] is False
            assert d["webhook_enabled"] is True

        # 2) POST /api/system/github-webhook 无需浏览器 CSRF，但强制验签
        ping_bytes = json.dumps({"zen": "test"}).encode("utf-8")
        req_ok = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/system/github-webhook",
            data=ping_bytes,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "X-GitHub-Event": "ping",
                "X-Hub-Signature-256": _sign_gh(ping_bytes, "whsec_live_987654"),
            },
        )
        with opener.open(req_ok, timeout=5) as r_wh:
            wh_d = json.loads(r_wh.read().decode("utf-8"))
            assert wh_d["ok"] is True and wh_d["event"] == "ping"

        # 3) 错误签名必须 403
        req_bad = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/system/github-webhook",
            data=ping_bytes,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "X-GitHub-Event": "ping",
                "X-Hub-Signature-256": "sha256=bad",
            },
        )
        with pytest.raises(urllib.error.HTTPError) as exc_info:
            opener.open(req_bad, timeout=5)
        assert exc_info.value.code == 403
    finally:
        srv.shutdown()
        srv.server_close()
