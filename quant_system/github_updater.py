"""PrismQuant 内置 GitHub 实时更新检查、HMAC Webhook 接收与安全 Fast-Forward 升级引擎。"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import subprocess
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from quant_system import __version__
from quant_system.io_utils import FileLock, atomic_write_json, safe_read_json
from quant_system.paths import ROOT, RUNTIME
from quant_system.runtime_config import (
    DEFAULT_RUNTIME_CONFIG_PATH,
    _runtime_config_lock_path,
    load_runtime_config,
    parse_strict_json,
)
from quant_system.secrets_store import get_secret

GITHUB_API_BASE = "https://api.github.com"
UPDATE_STATE_PATH = RUNTIME / "github_update_state.json"

_REPO_RE = re.compile(r"^([A-Za-z0-9_.-]{1,64}/[A-Za-z0-9_.-]{1,100})$")
_COMMIT_ID = re.compile(r"(?!0+$)(?:[0-9a-f]{40}|[0-9a-f]{64})")
_SEMVER_RE = re.compile(r"^v?(\d+)(?:\.(\d+))?(?:\.(\d+))?(?:[-.]?([A-Za-z][A-Za-z0-9.-]*))?$")

# 传输签名: (url, headers, timeout) -> (status_code, resp_headers_lower, body_bytes)
GitHubHttpGetFn = Callable[[str, dict[str, str], float], tuple[int, dict[str, str], bytes]]


def normalize_github_repo(raw: str | None) -> str:
    """将完整 GitHub URL、SSH 地址或 owner/repo 清洗为标准 owner/repo，非法返回空串。"""
    txt = str(raw or "").strip()
    if not txt:
        return ""
    txt = re.sub(r"^https?://(?:www\.)?github\.com/", "", txt, flags=re.IGNORECASE)
    txt = re.sub(r"^git@github\.com:", "", txt, flags=re.IGNORECASE)
    txt = txt.removesuffix(".git").strip("/")
    m = _REPO_RE.match(txt)
    return m.group(1) if m else ""


def parse_semver(raw: str | None) -> tuple[int, int, int, int, str] | None:
    """解析 SemVer 标签为可比较元组：(major, minor, patch, is_stable(1/0), prerelease)。"""
    txt = str(raw or "").strip()
    m = _SEMVER_RE.match(txt)
    if not m:
        return None
    major = int(m.group(1))
    minor = int(m.group(2) or 0)
    patch = int(m.group(3) or 0)
    pre = str(m.group(4) or "")
    return (major, minor, patch, 0 if pre else 1, pre)


def is_newer_semver(remote_tag: str | None, local_version: str | None) -> bool:
    """判断远端 Release/Tag 版本是否严格高于本机版本。"""
    r_ver = parse_semver(remote_tag)
    l_ver = parse_semver(local_version)
    if r_ver is None or l_ver is None:
        r_clean = str(remote_tag or "").strip().lstrip("vV")
        l_clean = str(local_version or "").strip().lstrip("vV")
        return bool(r_clean and l_clean and r_clean != l_clean)
    return r_ver > l_ver


def _run_git(
    args: list[str],
    *,
    cwd: Path = ROOT,
    timeout: float = 4.0,
) -> tuple[int, str, str]:
    try:
        run_env = dict(os.environ)
        run_env.setdefault("GIT_TERMINAL_PROMPT", "0")
        proc = subprocess.run(
            ["git", *args],
            cwd=str(cwd),
            env=run_env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
        return proc.returncode, proc.stdout.strip(), proc.stderr.strip()
    except (OSError, subprocess.SubprocessError) as err:
        return -1, "", str(err)


def _run_git_authenticated(
    args: list[str],
    *,
    token: str | None = None,
    cwd: Path = ROOT,
    timeout: float = 30.0,
) -> tuple[int, str, str]:
    """执行带可选 PAT 安全鉴权的 git 命令：绝不落盘，并脱敏全部输出。"""
    tok = str(token or "").strip()
    cmd_args = list(args)
    b64_auth = ""
    if tok:
        b64_auth = base64.b64encode(f"x-access-token:{tok}".encode("utf-8")).decode("ascii")
        cmd_args = ["-c", f"http.https://github.com/.extraheader=AUTHORIZATION: basic {b64_auth}", *cmd_args]
    rc, out, err = _run_git(cmd_args, cwd=cwd, timeout=timeout)
    if tok:
        out = out.replace(tok, "***").replace(b64_auth, "***")
        err = err.replace(tok, "***").replace(b64_auth, "***")
    return rc, out, err


def detect_local_git_info(repo_root: Path = ROOT) -> dict[str, Any]:
    """只读采集本机仓库版本、Git HEAD SHA、当前分支、脏工作区状态与 origin 远端。"""
    is_git_repo = (Path(repo_root) / ".git").exists()
    info: dict[str, Any] = {
        "local_version": str(__version__ or "0.11.0"),
        "is_git_repo": is_git_repo,
        "head_sha": "",
        "head_short_sha": "",
        "branch": "",
        "origin_url": "",
        "inferred_repo": "",
        "dirty": False,
        "dirty_files_count": 0,
    }
    if not is_git_repo:
        return info

    rc, sha, _ = _run_git(["rev-parse", "HEAD"], cwd=repo_root)
    if rc == 0 and sha:
        info["head_sha"] = sha
        info["head_short_sha"] = sha[:7]

    rc_b, br, _ = _run_git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=repo_root)
    if rc_b == 0 and br and br != "HEAD":
        info["branch"] = br

    rc_r, origin_u, _ = _run_git(["remote", "get-url", "origin"], cwd=repo_root)
    # 仅展示可验证的 GitHub 仓库，避免将用户信息、查询串或本地路径带入状态和通知。
    if rc_r == 0 and re.match(r"(?:https?://(?:www\.)?github\.com/|git@github\.com:)", origin_u, re.I):
        if repo := normalize_github_repo(origin_u):
            info["inferred_repo"] = repo
            info["origin_url"] = f"https://github.com/{repo}.git"

    rc_s, status_out, _ = _run_git(["status", "--porcelain", "--untracked-files=all"], cwd=repo_root)
    info["status_ok"] = rc_s == 0
    if rc_s == 0:
        lines = [ln for ln in status_out.splitlines() if ln.strip()]
        info["dirty"] = bool(lines)
        info["dirty_files_count"] = len(lines)

    return info


def _default_github_http_get(
    url: str,
    headers: dict[str, str],
    timeout: float = 8.0,
) -> tuple[int, dict[str, str], bytes]:
    """优先使用 httpx（自适应代理与 TLS），不可用时回退 urllib。"""
    try:
        import httpx

        with httpx.Client(timeout=timeout, follow_redirects=True, headers=headers) as cli:
            resp = cli.get(url)
            resp_headers = {str(k).lower(): str(v) for k, v in resp.headers.items()}
            return int(resp.status_code), resp_headers, bytes(resp.content)
    except Exception:  # noqa: BLE001
        req = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                resp_headers = {str(k).lower(): str(v) for k, v in resp.headers.items()}
                return int(resp.status), resp_headers, resp.read()
        except urllib.error.HTTPError as http_err:
            resp_headers = {str(k).lower(): str(v) for k, v in http_err.headers.items()} if http_err.headers else {}
            body = http_err.read() if hasattr(http_err, "read") else b""
            return int(http_err.code), resp_headers, body


def _load_state(state_path: Path = UPDATE_STATE_PATH) -> dict[str, Any]:
    raw = safe_read_json(state_path, default={})
    return dict(raw) if isinstance(raw, dict) else {}


def _save_state(state: dict[str, Any], state_path: Path = UPDATE_STATE_PATH) -> None:
    try:
        state_path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_json(state_path, state, indent=2)
    except OSError:
        pass


def verify_github_webhook_signature(raw_body: bytes, signature_header: str | None, secret: str | None) -> bool:
    """严格校验 GitHub Webhook X-Hub-Signature-256 (HMAC-SHA256)，使用恒定时间比对。"""
    sec = str(secret or "").strip()
    sig = str(signature_header or "").strip()
    if not sec or not sig.startswith("sha256="):
        return False
    expected = "sha256=" + hmac.new(sec.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected.lower(), sig.lower())


def get_update_status(
    *,
    config_path: Path | None = None,
    secrets_path: Path | None = None,
    state_path: Path = UPDATE_STATE_PATH,
    repo_root: Path = ROOT,
    repo_override: str | None = None,
    channel_override: str | None = None,
    branch_override: str | None = None,
) -> dict[str, Any]:
    """只读汇总本机仓库状态、用户更新开关与最近一次远端检查/Webhook 推送快照（零外网请求）。"""
    cfg = load_runtime_config(config_path)
    local = detect_local_git_info(repo_root=repo_root)
    saved = _load_state(state_path)
    eff_repo = normalize_github_repo(repo_override) if repo_override else (cfg.github_update_repo or local.get("inferred_repo", ""))
    eff_channel = str(channel_override or cfg.github_update_channel or "releases").strip().lower()
    if eff_channel not in {"releases", "commits"}:
        eff_channel = "releases"
    eff_branch = str(branch_override or cfg.github_update_branch or local.get("branch") or "master").strip() or "master"
    token_set = bool(get_secret("github_update_token", env_var="GITHUB_TOKEN", path=secrets_path))
    wh_secret_set = bool(get_secret("github_webhook_secret", env_var="PRISMQUANT_GITHUB_WEBHOOK_SECRET", path=secrets_path))

    preflight = _update_preflight(Path(config_path or DEFAULT_RUNTIME_CONFIG_PATH), repo_root, local)
    apply_block_reason = preflight.get("error", "")
    if preflight["ok"] and (eff_repo, eff_branch) != (preflight["repo"], preflight["branch"]):
        apply_block_reason = "查询的仓库或分支与本机更新配置不一致"
    can_apply = not apply_block_reason

    return {
        "ok": True,
        "enabled": bool(cfg.github_update_enabled),
        "notify_enabled": bool(cfg.github_update_notify),
        "webhook_enabled": bool(cfg.github_webhook_enabled),
        "channel": eff_channel,
        "repo": eff_repo,
        "configured_repo": cfg.github_update_repo,
        "branch": eff_branch,
        "poll_minutes": int(cfg.github_update_poll_minutes),
        "token_configured": token_set,
        "webhook_secret_configured": wh_secret_set,
        "webhook_path": "/api/system/github-webhook",
        "local": local,
        "update_available": bool(saved.get("update_available", False)) and (saved.get("repo") == eff_repo),
        "latest_id": str(saved.get("latest_id") or "") if saved.get("repo") == eff_repo else "",
        "latest_label": str(saved.get("latest_label") or "") if saved.get("repo") == eff_repo else "",
        "latest_title": str(saved.get("latest_title") or "") if saved.get("repo") == eff_repo else "",
        "latest_notes": str(saved.get("latest_notes") or "") if saved.get("repo") == eff_repo else "",
        "latest_url": str(saved.get("latest_url") or "") if saved.get("repo") == eff_repo else "",
        "latest_published_utc": str(saved.get("latest_published_utc") or "") if saved.get("repo") == eff_repo else "",
        "ahead_by": int(saved.get("ahead_by") or 0) if saved.get("repo") == eff_repo else 0,
        "recent_commits": list(saved.get("recent_commits") or []) if saved.get("repo") == eff_repo else [],
        "source_kind": str(saved.get("source_kind") or "") if saved.get("repo") == eff_repo else "",
        "last_checked_utc": str(saved.get("last_checked_utc") or ""),
        "last_check_status": str(saved.get("last_check_status") or "never"),
        "last_error": str(saved.get("last_error") or ""),
        "last_webhook_utc": str(saved.get("last_webhook_utc") or ""),
        "last_webhook_event": str(saved.get("last_webhook_event") or ""),
        "can_apply_update": can_apply,
        "apply_block_reason": apply_block_reason,
    }


def check_github_updates(
    *,
    config_path: Path | None = None,
    secrets_path: Path | None = None,
    state_path: Path = UPDATE_STATE_PATH,
    repo_root: Path = ROOT,
    repo_override: str | None = None,
    channel_override: str | None = None,
    branch_override: str | None = None,
    force: bool = False,
    http_get: GitHubHttpGetFn | None = None,
    timeout: float = 8.0,
) -> dict[str, Any]:
    """向 GitHub API 发起 Releases 或 Commits 更新检查（内置 ETag/304 省配额缓存）。"""
    cfg = load_runtime_config(config_path)
    local = detect_local_git_info(repo_root=repo_root)
    saved = _load_state(state_path)
    eff_repo = normalize_github_repo(repo_override) if repo_override is not None else (cfg.github_update_repo or local.get("inferred_repo", ""))
    eff_channel = str(channel_override or cfg.github_update_channel or "releases").strip().lower()
    if eff_channel not in {"releases", "commits"}:
        eff_channel = "releases"
    eff_branch = str(branch_override or cfg.github_update_branch or local.get("branch") or "master").strip() or "master"

    def _ret_status() -> dict[str, Any]:
        return get_update_status(
            config_path=config_path,
            secrets_path=secrets_path,
            state_path=state_path,
            repo_root=repo_root,
            repo_override=eff_repo,
            channel_override=eff_channel,
            branch_override=eff_branch,
        )

    now_iso = datetime.now(timezone.utc).isoformat()
    if not eff_repo:
        return {
            **_ret_status(),
            "ok": False,
            "error": "尚未配置 GitHub 仓库（格式 owner/repo），且本机未绑定 GitHub origin 远端",
        }

    token = get_secret("github_update_token", env_var="GITHUB_TOKEN", path=secrets_path)
    headers: dict[str, str] = {
        "Accept": "application/vnd.github+json",
        "User-Agent": f"PrismQuant/{local['local_version']}",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"

    cache_match = (
        not force
        and saved.get("repo") == eff_repo
        and saved.get("channel") == eff_channel
        and (eff_channel != "commits" or saved.get("branch") == eff_branch)
    )
    if cache_match and saved.get("etag"):
        headers["If-None-Match"] = str(saved["etag"])

    fetcher = http_get or _default_github_http_get
    new_state = dict(saved)
    new_state.update({
        "repo": eff_repo,
        "channel": eff_channel,
        "branch": eff_branch,
        "last_checked_utc": now_iso,
    })

    try:
        if eff_channel == "releases":
            url = f"{GITHUB_API_BASE}/repos/{eff_repo}/releases/latest"
            status_code, resp_hdrs, body = fetcher(url, headers, timeout)
            if status_code == 304 and cache_match:
                new_state["last_check_status"] = "not_modified"
                new_state["last_error"] = ""
                _save_state(new_state, state_path)
                out = _ret_status()
                out["cache_hit_304"] = True
                return out

            if status_code == 404:
                # 仓库尚无正式 Release -> 优雅降级查询最新 Tag
                tag_headers = {k: v for k, v in headers.items() if k != "If-None-Match"}
                t_code, t_hdrs, t_body = fetcher(f"{GITHUB_API_BASE}/repos/{eff_repo}/tags?per_page=1", tag_headers, timeout)
                if t_code == 200:
                    tags = json.loads(t_body.decode("utf-8") or "[]")
                    if isinstance(tags, list) and tags:
                        top = tags[0]
                        tag_name = str(top.get("name") or "")
                        commit_sha = str((top.get("commit") or {}).get("sha") or "")
                        new_state.update({
                            "etag": t_hdrs.get("etag", ""),
                            "source_kind": "tags",
                            "latest_id": tag_name,
                            "latest_label": tag_name,
                            "latest_title": f"Tag {tag_name}",
                            "latest_notes": f"Commit {commit_sha[:7]}" if commit_sha else "",
                            "latest_url": f"https://github.com/{eff_repo}/releases/tag/{tag_name}",
                            "latest_published_utc": "",
                            "update_available": is_newer_semver(tag_name, local["local_version"]),
                            "ahead_by": 0,
                            "recent_commits": [],
                            "last_check_status": "ok",
                            "last_error": "",
                        })
                        _save_state(new_state, state_path)
                        return _ret_status()
                    new_state.update({
                        "source_kind": "releases",
                        "update_available": False,
                        "last_check_status": "no_releases",
                        "last_error": "该仓库暂未发布任何 Release 或 Tag（可切换为「分支最新 Commits」通道跟踪提交）",
                    })
                    _save_state(new_state, state_path)
                    out = _ret_status()
                    out["ok"] = True
                    return out
                raise RuntimeError(f"GitHub API HTTP {t_code}（请检查仓库名 {eff_repo} 是否存在或私有仓库需配置 Token）")

            if status_code != 200:
                msg = _extract_github_err(body, status_code)
                raise RuntimeError(msg)

            data = json.loads(body.decode("utf-8") or "{}")
            tag_name = str(data.get("tag_name") or "").strip()
            rel_name = str(data.get("name") or tag_name).strip()
            rel_body = str(data.get("body") or "").strip()[:1600]
            rel_url = str(data.get("html_url") or f"https://github.com/{eff_repo}/releases").strip()
            pub_at = str(data.get("published_at") or data.get("created_at") or "").strip()
            new_state.update({
                "etag": resp_hdrs.get("etag", ""),
                "source_kind": "release",
                "latest_id": tag_name,
                "latest_label": tag_name,
                "latest_title": rel_name,
                "latest_notes": rel_body,
                "latest_url": rel_url,
                "latest_published_utc": pub_at,
                "update_available": is_newer_semver(tag_name, local["local_version"]),
                "ahead_by": 0,
                "recent_commits": [],
                "last_check_status": "ok",
                "last_error": "",
            })
            _save_state(new_state, state_path)
            return _ret_status()

        # commits 通道
        url = f"{GITHUB_API_BASE}/repos/{eff_repo}/commits/{eff_branch}"
        status_code, resp_hdrs, body = fetcher(url, headers, timeout)
        if status_code == 304 and cache_match:
            new_state["last_check_status"] = "not_modified"
            new_state["last_error"] = ""
            _save_state(new_state, state_path)
            out = _ret_status()
            out["cache_hit_304"] = True
            return out

        if status_code != 200:
            raise RuntimeError(_extract_github_err(body, status_code))

        data = json.loads(body.decode("utf-8") or "{}")
        remote_sha = str(data.get("sha") or "").strip()
        commit_obj = data.get("commit") if isinstance(data.get("commit"), dict) else {}
        commit_msg = str(commit_obj.get("message") or "").strip()
        first_line = commit_msg.splitlines()[0][:140] if commit_msg else ""
        author_obj = commit_obj.get("committer") or commit_obj.get("author") or {}
        pub_at = str(author_obj.get("date") or "").strip()
        html_url = str(data.get("html_url") or f"https://github.com/{eff_repo}/commit/{remote_sha}").strip()

        local_sha = str(local.get("head_sha") or "")
        is_avail = bool(remote_sha and (not local_sha or remote_sha != local_sha))
        ahead_by = 0
        recent_commits: list[dict[str, str]] = []
        if is_avail and local_sha:
            try:
                cmp_headers = {k: v for k, v in headers.items() if k != "If-None-Match"}
                c_code, _, c_body = fetcher(
                    f"{GITHUB_API_BASE}/repos/{eff_repo}/compare/{local_sha}...{remote_sha}",
                    cmp_headers,
                    timeout,
                )
                if c_code == 200:
                    cmp_data = json.loads(c_body.decode("utf-8") or "{}")
                    cmp_status = str(cmp_data.get("status") or "")
                    ahead_by = int(cmp_data.get("ahead_by") or 0)
                    # 若本机领先远端（behind/identical）且远端无新提交，则不误报有更新
                    if cmp_status in {"identical", "behind"} and ahead_by == 0:
                        is_avail = False
                    for c_item in (cmp_data.get("commits") or [])[-5:]:
                        c_meta = c_item.get("commit") or {}
                        c_msg = str(c_meta.get("message") or "").splitlines()[0][:120]
                        recent_commits.append({
                            "sha": str(c_item.get("sha") or "")[:7],
                            "message": c_msg,
                            "url": str(c_item.get("html_url") or ""),
                        })
                    recent_commits.reverse()
            except Exception:  # noqa: BLE001
                pass

        new_state.update({
            "etag": resp_hdrs.get("etag", ""),
            "source_kind": "commit",
            "latest_id": remote_sha,
            "latest_label": f"{eff_branch}@{remote_sha[:7]}" if remote_sha else eff_branch,
            "latest_title": first_line or f"Commit {remote_sha[:7]}",
            "latest_notes": commit_msg[:1600],
            "latest_url": html_url,
            "latest_published_utc": pub_at,
            "update_available": is_avail,
            "ahead_by": ahead_by,
            "recent_commits": recent_commits,
            "last_check_status": "ok",
            "last_error": "",
        })
        _save_state(new_state, state_path)
        return _ret_status()
    except Exception as err:  # noqa: BLE001
        new_state["last_check_status"] = "error"
        new_state["last_error"] = str(err)[:260]
        _save_state(new_state, state_path)
        out = _ret_status()
        out["ok"] = False
        out["error"] = new_state["last_error"]
        return out


def _extract_github_err(body: bytes, status_code: int) -> str:
    try:
        obj = json.loads(body.decode("utf-8", errors="replace"))
        if isinstance(obj, dict) and obj.get("message"):
            return f"GitHub API HTTP {status_code}: {obj['message']}"
    except Exception:  # noqa: BLE001
        pass
    return f"GitHub API HTTP {status_code}"


def handle_github_webhook_event(
    *,
    raw_body: bytes,
    event_type: str | None,
    signature_header: str | None,
    config_path: Path | None = None,
    secrets_path: Path | None = None,
    state_path: Path = UPDATE_STATE_PATH,
    repo_root: Path = ROOT,
) -> tuple[int, dict[str, Any]]:
    """处理 GitHub 实时 Webhook 推送（强制开关检查 + HMAC-SHA256 验签 + 仓库核验）。"""
    cfg = load_runtime_config(config_path)
    if not cfg.github_webhook_enabled:
        return 403, {"ok": False, "error": "GitHub Webhook 实时接收未开启（请在「设置 -> 软件更新」中手动启用）"}

    secret = get_secret("github_webhook_secret", env_var="PRISMQUANT_GITHUB_WEBHOOK_SECRET", path=secrets_path)
    if not secret:
        return 403, {"ok": False, "error": "未配置 Webhook Secret，已拒绝未签名推送"}
    if not verify_github_webhook_signature(raw_body, signature_header, secret):
        return 403, {"ok": False, "error": "Webhook X-Hub-Signature-256 签名验证失败"}

    try:
        payload = parse_strict_json(raw_body)
    except (ValueError, RecursionError):
        return 400, {"ok": False, "error": "Webhook 请求体非合法 JSON"}
    if not isinstance(payload, dict):
        return 400, {"ok": False, "error": "Webhook 请求体必须为 JSON 对象"}

    ev = str(event_type or "").strip().lower()
    now_iso = datetime.now(timezone.utc).isoformat()
    local = detect_local_git_info(repo_root=repo_root)
    eff_repo = cfg.github_update_repo or local.get("inferred_repo", "")
    repo_obj = payload.get("repository") if isinstance(payload.get("repository"), dict) else {}
    ev_repo = normalize_github_repo(str(repo_obj.get("full_name") or ""))

    if ev == "ping":
        saved = _load_state(state_path)
        saved["last_webhook_utc"] = now_iso
        saved["last_webhook_event"] = "ping"
        _save_state(saved, state_path)
        return 200, {"ok": True, "event": "ping", "message": "PrismQuant GitHub Webhook 握手成功"}

    if eff_repo and ev_repo and ev_repo.lower() != eff_repo.lower():
        return 403, {"ok": False, "error": "事件仓库与已配置监控仓库不一致，已忽略"}

    saved = _load_state(state_path)
    saved["last_webhook_utc"] = now_iso
    saved["last_webhook_event"] = ev or "unknown"
    if eff_repo or ev_repo:
        saved["repo"] = eff_repo or ev_repo

    updated_flag = False
    if ev == "release":
        action = str(payload.get("action") or "").strip().lower()
        rel = payload.get("release") if isinstance(payload.get("release"), dict) else {}
        tag_name = str(rel.get("tag_name") or "").strip()
        if action in {"published", "released", "created", ""} and tag_name:
            saved.update({
                "channel": "releases",
                "source_kind": "webhook_release",
                "latest_id": tag_name,
                "latest_label": tag_name,
                "latest_title": str(rel.get("name") or tag_name).strip(),
                "latest_notes": str(rel.get("body") or "").strip()[:1600],
                "latest_url": str(rel.get("html_url") or f"https://github.com/{saved.get('repo')}/releases/tag/{tag_name}"),
                "latest_published_utc": str(rel.get("published_at") or now_iso),
                "update_available": is_newer_semver(tag_name, local["local_version"]),
                "last_checked_utc": now_iso,
                "last_check_status": "webhook_ok",
                "last_error": "",
            })
            updated_flag = True
    elif ev == "push":
        ref = str(payload.get("ref") or "").strip()
        target_branch = cfg.github_update_branch or local.get("branch") or "master"
        if ref == f"refs/heads/{target_branch}":
            after_sha = str(payload.get("after") or "").strip()
            head_c = payload.get("head_commit") if isinstance(payload.get("head_commit"), dict) else {}
            msg = str(head_c.get("message") or "").strip()
            first_line = msg.splitlines()[0][:140] if msg else f"Push {after_sha[:7]}"
            commits_raw = payload.get("commits") if isinstance(payload.get("commits"), list) else []
            recent = [
                {
                    "sha": str(c.get("id") or "")[:7],
                    "message": str(c.get("message") or "").splitlines()[0][:120],
                    "url": str(c.get("url") or ""),
                }
                for c in commits_raw[-5:]
                if isinstance(c, dict)
            ]
            recent.reverse()
            is_avail = bool(after_sha and (not local.get("head_sha") or after_sha != local.get("head_sha")))
            saved.update({
                "channel": "commits",
                "branch": target_branch,
                "source_kind": "webhook_push",
                "latest_id": after_sha,
                "latest_label": f"{target_branch}@{after_sha[:7]}" if after_sha else target_branch,
                "latest_title": first_line,
                "latest_notes": msg[:1600],
                "latest_url": str(head_c.get("url") or payload.get("compare") or ""),
                "latest_published_utc": str(head_c.get("timestamp") or now_iso),
                "update_available": is_avail,
                "ahead_by": len(commits_raw),
                "recent_commits": recent,
                "last_checked_utc": now_iso,
                "last_check_status": "webhook_ok",
                "last_error": "",
            })
            updated_flag = True

    _save_state(saved, state_path)
    return 200, {
        "ok": True,
        "event": ev,
        "updated": updated_flag,
        "latest_label": saved.get("latest_label", ""),
        "update_available": bool(saved.get("update_available", False)),
    }


def _blocked_update(code: str, message: str) -> dict[str, Any]:
    return {"ok": False, "blocked_reason": code, "error": message}


def _check_update_tree(local: dict[str, Any], branch: str, expected: str | None = None) -> dict[str, Any] | None:
    if not local.get("is_git_repo"):
        return _blocked_update("not_git_repo", "当前目录不是 Git 仓库，请通过发行版安装包升级")
    if local.get("dirty") is not False:
        return _blocked_update("dirty_worktree", "本机存在未提交修改，已拒绝自动覆盖")
    if local.get("status_ok") is not True:
        return _blocked_update("status_unknown", "无法确认本机工作区是否干净")
    if local.get("branch") != branch:
        return _blocked_update("branch_changed", "当前分支与已配置的目标分支不一致")
    sha = local.get("head_sha")
    if not isinstance(sha, str) or not _COMMIT_ID.fullmatch(sha) or (expected and sha != expected):
        return _blocked_update("head_changed", "无法确认当前提交或本地提交已变化")
    return None


def _update_preflight(path: Path, repo_root: Path, local: dict[str, Any] | None = None) -> dict[str, Any]:
    """仅使用本地信息，界面预检与实际应用共用同一套准入规则。"""
    try:
        snapshot = path.read_bytes()
        cfg = parse_strict_json(snapshot)
    except (OSError, ValueError, RecursionError):
        cfg = None
    if not isinstance(cfg, dict):
        return _blocked_update("invalid_config", "无法核实更新配置，已拒绝更新")
    if (cfg.get("execution_mode") != "paper" or cfg.get("live_auto_trade_enabled") is not False
            or cfg.get("prediction_live_enabled") is not False):
        return _blocked_update("live_mode_active", "必须明确处于模拟模式并关闭实盘后才能更新")

    # 使用原始配置，不从本地远端推断，也不以清洗、截断或默认值替换非法输入。
    repo = cfg.get("github_update_repo")
    branch = cfg.get("github_update_branch")
    if not repo:
        return _blocked_update("missing_repo", "请先在设置中填写 GitHub 仓库（owner/repo）")
    if (not isinstance(repo, str) or not _REPO_RE.fullmatch(repo)
            or any(p in (".", "..") for p in repo.split("/"))):
        return _blocked_update("invalid_repo", "仓库标识格式非法，应为 owner/repo")
    if (not isinstance(branch, str) or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_./-]{0,63}", branch)
            or ".." in branch or branch.endswith(".") or branch == "HEAD"
            or any(not p or p.startswith(".") or p.endswith(".lock") for p in branch.split("/"))):
        return _blocked_update("invalid_branch", "目标分支无效")
    if local is None:
        local = detect_local_git_info(repo_root=repo_root)
    if problem := _check_update_tree(local, branch):
        return problem
    remote = f"https://github.com/{repo}.git"
    # --get-url 只解析本机重写规则，不连接远端。凭据不得发往改写后的地址。
    rc, resolved, _ = _run_git(["ls-remote", "--get-url", remote], cwd=repo_root)
    if rc or resolved != remote:
        return _blocked_update("source_changed", "更新源无法核实或已被本地规则重写")
    return {"ok": True, "repo": repo, "branch": branch, "remote": remote,
            "head": local["head_sha"], "config_digest": hashlib.sha256(snapshot).hexdigest()}


def apply_github_update(
    *,
    config_path: Path | None = None,
    secrets_path: Path | None = None,
    state_path: Path = UPDATE_STATE_PATH,
    repo_root: Path = ROOT,
    timeout: float = 30.0,
) -> dict[str, Any]:
    """只把已配置分支一次获取的完整提交快进到同名本地分支。"""

    path = Path(config_path or DEFAULT_RUNTIME_CONFIG_PATH)
    plan = _update_preflight(path, repo_root)
    if not plan["ok"]:
        return plan
    before_sha, remote, branch = plan["head"], plan["remote"], plan["branch"]
    token = get_secret("github_update_token", env_var="GITHUB_TOKEN", path=secrets_path)
    # 每次使用独立本地引用，抵御其他拉取操作覆盖共享的 FETCH_HEAD。
    ref = "refs/prismquant/updates/" + secrets.token_hex(16)
    rc, _, _ = _run_git_authenticated(
        ["fetch", "--no-tags", "--no-write-fetch-head", "--no-recurse-submodules",
         remote, f"refs/heads/{branch}:{ref}"],
        token=token, cwd=repo_root, timeout=timeout,
    )
    if rc:
        return _blocked_update("fetch_failed", "获取指定分支失败，请核对网络和访问权限")
    rc, target, _ = _run_git(["rev-parse", "--verify", ref + "^{commit}"], cwd=repo_root)
    if rc or not isinstance(target, str) or not _COMMIT_ID.fullmatch(target) or len(target) != len(before_sha):
        return _blocked_update("target_unknown", "无法核实获取的提交")
    # 仅在临时引用仍指向本次提交时清理。后续只按完整编号快进。
    rc, _, _ = _run_git(["update-ref", "-d", ref, target], cwd=repo_root)
    if rc:
        return _blocked_update("target_changed", "临时引用已改变或无法清理，已取消更新")
    if before_sha != target:
        rc, _, _ = _run_git(["merge-base", "--is-ancestor", before_sha, target], cwd=repo_root)
        if rc:
            return _blocked_update("ff_only_failed", "本地提交无法快进到指定版本")

    # 获取期间允许切换运行模式，仅在本地最终确认和快进时保持配置锁。
    try:
        with FileLock(_runtime_config_lock_path(path)):
            pyproj_before = _file_sha256(Path(repo_root) / "pyproject.toml")
            if problem := _check_update_tree(detect_local_git_info(repo_root=repo_root), branch, before_sha):
                return problem
            if _file_sha256(path) != plan["config_digest"]:
                return _blocked_update("config_changed", "更新期间配置已变化，请重新确认")
            if before_sha != target:
                rc, _, _ = _run_git(
                    ["merge", "--ff-only", "--no-autostash", "--no-overwrite-ignore", target],
                    cwd=repo_root, timeout=timeout,
                )
                if rc:
                    return _blocked_update("ff_only_failed", "快进失败，请核查本地状态")
                if problem := _check_update_tree(detect_local_git_info(repo_root=repo_root), branch, target):
                    return problem
    except OSError:
        return _blocked_update("config_unknown", "无法重新核实配置，请核查本地状态")
    after_sha = target
    pyproj_after = _file_sha256(Path(repo_root) / "pyproject.toml")
    deps_changed = bool(pyproj_before and pyproj_after and pyproj_before != pyproj_after)

    saved = _load_state(state_path)
    if after_sha and after_sha != before_sha:
        saved["update_available"] = False
        saved["last_applied_utc"] = datetime.now(timezone.utc).isoformat()
        _save_state(saved, state_path)

    return {
        "ok": True,
        "changed": bool(after_sha and after_sha != before_sha),
        "before_sha": before_sha[:7],
        "after_sha": after_sha[:7],
        "deps_changed": deps_changed,
        "restart_required": bool(after_sha and after_sha != before_sha),
        "output": "已完成快进更新" if after_sha != before_sha else "已是最新版本",
        "message": (
            f"更新完成：{before_sha[:7]} -> {after_sha[:7]}。"
            + ("检测到 pyproject.toml 依赖变动，建议运行 `pip install -e .` 后重启看板。" if deps_changed else "请重启 PrismQuant 看板与模拟盘以加载最新代码。")
            if (after_sha and after_sha != before_sha)
            else "当前代码已是最新，无需重启。"
        ),
    }


def _file_sha256(path: Path) -> str:
    if not path.is_file():
        return ""
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return ""


class GitHubUpdateWatcher:
    """后台按用户开关运行的轻量 GitHub 更新轮询守护（关闭时零外网请求）。"""

    def __init__(
        self,
        *,
        config_path: Path | None = None,
        secrets_path: Path | None = None,
        state_path: Path = UPDATE_STATE_PATH,
    ) -> None:
        self.config_path = config_path
        self.secrets_path = secrets_path
        self.state_path = state_path
        self._stop_ev = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._last_poll_mono: float = 0.0

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_ev.clear()
            self._thread = threading.Thread(target=self._run_loop, name="pq-github-updater", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop_ev.set()

    def _run_loop(self) -> None:
        # 延迟 15 秒首检，避免拖慢看板冷启动
        if self._stop_ev.wait(15.0):
            return
        while not self._stop_ev.is_set():
            try:
                cfg = load_runtime_config(self.config_path)
                if cfg.github_update_enabled:
                    interval_s = max(300.0, float(cfg.github_update_poll_minutes) * 60.0)
                    now_m = time.monotonic()
                    if self._last_poll_mono <= 0.0 or (now_m - self._last_poll_mono) >= interval_s:
                        local = detect_local_git_info()
                        if cfg.github_update_repo or local.get("inferred_repo"):
                            check_github_updates(
                                config_path=self.config_path,
                                secrets_path=self.secrets_path,
                                state_path=self.state_path,
                                force=False,
                            )
                        self._last_poll_mono = now_m
            except Exception:  # noqa: BLE001
                pass
            if self._stop_ev.wait(30.0):
                break


_WATCHER_LOCK = threading.Lock()
_WATCHER: GitHubUpdateWatcher | None = None


def ensure_github_update_watcher(
    *,
    config_path: Path | None = None,
    secrets_path: Path | None = None,
) -> GitHubUpdateWatcher:
    global _WATCHER
    with _WATCHER_LOCK:
        if _WATCHER is None:
            _WATCHER = GitHubUpdateWatcher(config_path=config_path, secrets_path=secrets_path)
        _WATCHER.start()
        return _WATCHER
