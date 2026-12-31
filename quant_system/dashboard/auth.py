"""PrismQuant 可选本地管理员账户认证与首次引导状态管理器。

设计原则：
1. 默认免登（enabled=False），保持本机 127.0.0.1 零配置极速体验；
2. 用户可随时在首次引导向导或「设置 → 安全金库与账户」一键开启管理员登录保护，
   自由设置管理员用户名、显示名与密码；
3. 密码仅以 Python 标准库 hashlib.scrypt + 16 字节随机盐派生存储，绝不落盘明文；
4. 会话采用 HttpOnly + SameSite=Strict Cookie，附带防暴力破解失败退避锁定。
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import threading
import time
from datetime import datetime, timezone
from http.cookies import SimpleCookie
from pathlib import Path
from typing import Any

from quant_system.io_utils import atomic_write_json, safe_read_json

AUTH_COOKIE_NAME = "pq_admin_session"
SESSION_TTL_SECONDS = 24 * 3600
MAX_FAILED_ATTEMPTS = 5
LOCKOUT_SECONDS = 60
FACTORY_RESET_PHRASE = "RESET-PRISMQUANT"

_USERNAME_RE = re.compile(r"^[A-Za-z0-9_.-]{2,32}$")


def _utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _hash_password(password: str, salt_hex: str | None = None) -> tuple[str, str]:
    salt = bytes.fromhex(salt_hex) if salt_hex else secrets.token_bytes(16)
    dk = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=16384,
        r=8,
        p=1,
        dklen=32,
    )
    return salt.hex(), dk.hex()


def _verify_password(password: str, salt_hex: str, expected_hash_hex: str) -> bool:
    if not password or not salt_hex or not expected_hash_hex:
        return False
    try:
        _, actual = _hash_password(password, salt_hex=salt_hex)
        return hmac.compare_digest(actual, expected_hash_hex)
    except Exception:
        return False


def extract_session_cookie(cookie_header: str | None) -> str:
    raw = str(cookie_header or "").strip()
    if not raw:
        return ""
    jar = SimpleCookie()
    try:
        jar.load(raw)
    except Exception:
        return ""
    morsel = jar.get(AUTH_COOKIE_NAME)
    return str(morsel.value).strip() if morsel is not None else ""


def build_session_cookie_header(token: str, *, clear: bool = False) -> str:
    if clear or not token:
        return f"{AUTH_COOKIE_NAME}=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0"
    return f"{AUTH_COOKIE_NAME}={token}; Path=/; HttpOnly; SameSite=Strict; Max-Age={SESSION_TTL_SECONDS}"


class DashboardAuthManager:
    """本地管理员账户认证、会话验证与首次引导状态持久化。"""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.seal_path = self.path.parent / ".pq_admin_seal.json"
        self._lock = threading.RLock()
        self._sessions: dict[str, dict[str, Any]] = {}
        self._failed_attempts: int = 0
        self._lockout_until: float = 0.0

    def _read_seal(self) -> dict[str, Any]:
        raw = safe_read_json(self.seal_path, default=None)
        return raw if isinstance(raw, dict) else {}

    def _write_seal(self, *, enrolled: bool, username: str) -> None:
        if enrolled:
            atomic_write_json(
                self.seal_path,
                {
                    "enrolled": True,
                    "username": str(username or "admin"),
                    "updated_at": _utc_iso(),
                },
            )
        else:
            try:
                if self.seal_path.is_file():
                    self.seal_path.unlink()
            except OSError:
                pass

    def is_tamper_locked(self) -> bool:
        """若曾启用管理员保护，但 dashboard_auth.json 被恶意删除或破坏，则进入防篡改锁定态，绝不退回免登。"""
        with self._lock:
            seal = self._read_seal()
            if not seal.get("enrolled"):
                return False
            if not self.path.is_file():
                return True
            state = self._load_raw()
            return not (state["enabled"] and state["password_hash"])

    def _load_raw(self) -> dict[str, Any]:
        raw = safe_read_json(self.path, default=None)
        if not isinstance(raw, dict):
            return {
                "enabled": False,
                "username": "admin",
                "display_name": "Admin",
                "role": "admin",
                "password_salt": "",
                "password_hash": "",
                "onboarding_completed": False,
                "launch_mode": "zero_api",
                "updated_at": "",
            }
        return {
            "enabled": bool(raw.get("enabled", False)),
            "username": str(raw.get("username") or "admin").strip() or "admin",
            "display_name": str(raw.get("display_name") or raw.get("username") or "Admin").strip() or "Admin",
            "role": str(raw.get("role") or "admin").strip() or "admin",
            "password_salt": str(raw.get("password_salt") or ""),
            "password_hash": str(raw.get("password_hash") or ""),
            "onboarding_completed": bool(raw.get("onboarding_completed", False)),
            "launch_mode": str(raw.get("launch_mode") or "zero_api").strip() or "zero_api",
            "updated_at": str(raw.get("updated_at") or ""),
        }

    def _save_raw(self, data: dict[str, Any]) -> None:
        payload = dict(data)
        payload["updated_at"] = _utc_iso()
        atomic_write_json(self.path, payload)

    def _prune_sessions(self) -> None:
        now = time.time()
        expired = [tok for tok, meta in self._sessions.items() if float(meta.get("exp", 0.0)) <= now]
        for tok in expired:
            self._sessions.pop(tok, None)

    def is_enabled(self) -> bool:
        with self._lock:
            if self.is_tamper_locked():
                return True
            state = self._load_raw()
            return bool(state["enabled"] and state["password_hash"])

    def session_current(self, token: str | None) -> bool:
        """提交前只查原登录是否仍在，不等待锁、不延长登录时间。"""
        if not token or not self._lock.acquire(blocking=False):
            return False
        try:
            entry = self._sessions.get(token)
            return bool(entry and entry["exp"] > time.time())
        finally:
            self._lock.release()

    def is_authenticated(self, token: str | None) -> bool:
        with self._lock:
            if self.is_tamper_locked():
                return False
            state = self._load_raw()
            if not (state["enabled"] and state["password_hash"]):
                return True
            if not token:
                return False
            self._prune_sessions()
            sess = self._sessions.get(token)
            if not sess:
                return False
            sess["exp"] = time.time() + SESSION_TTL_SECONDS
            return True

    def status(
        self,
        token: str | None = None,
        *,
        is_fresh_workspace: bool = False,
        totp_enrolled: bool = False,
    ) -> dict[str, Any]:
        with self._lock:
            tamper_locked = self.is_tamper_locked()
            seal = self._read_seal()
            state = self._load_raw()
            enabled = tamper_locked or bool(state["enabled"] and state["password_hash"])
            authed = self.is_authenticated(token)
            file_exists = self.path.is_file()
            onboarding_completed = bool(state["onboarding_completed"]) if file_exists else (not is_fresh_workspace)
            lockout_rem = max(0, int(round(self._lockout_until - time.time())))
            eff_user = str(seal.get("username") or state["username"]) if tamper_locked else state["username"]
            return {
                "ok": True,
                "enabled": enabled,
                "tamper_locked": tamper_locked,
                "totp_enrolled": bool(totp_enrolled),
                "authenticated": authed,
                "has_password": bool(state["password_hash"]),
                "username": eff_user,
                "display_name": state["display_name"] if not tamper_locked else eff_user,
                "role": state["role"],
                "onboarding_completed": onboarding_completed,
                "should_show_onboarding": (not onboarding_completed) and authed,
                "launch_mode": state["launch_mode"],
                "lockout_remaining_sec": lockout_rem,
                "updated_at": state["updated_at"],
            }

    def setup_account(
        self,
        *,
        enabled: bool,
        username: str | None = None,
        display_name: str | None = None,
        password: str | None = None,
        current_password: str | None = None,
        session_token: str | None = None,
    ) -> tuple[int, dict[str, Any], str | None]:
        """创建/更新本地管理员账户或开关登录保护。返回 (status_code, payload, new_cookie_token_or_None)。"""
        with self._lock:
            state = self._load_raw()
            was_enabled = bool(state["enabled"] and state["password_hash"])
            if was_enabled and not self.is_authenticated(session_token):
                return 401, {"ok": False, "code": "AUTH_REQUIRED", "error": "请先登录管理员账户后再修改安全配置"}, None

            # 修改已启用的密码或关闭登录保护时，要求校验当前密码（首次启用免旧密码）
            if was_enabled and (not enabled or (password is not None and password != "")):
                if not current_password or not _verify_password(
                    str(current_password), state["password_salt"], state["password_hash"]
                ):
                    return 403, {"ok": False, "code": "CURRENT_PASSWORD_INVALID", "error": "当前管理员密码校验失败"}, None

            next_user = str(username if username is not None else state["username"]).strip()
            if not _USERNAME_RE.match(next_user):
                return 400, {
                    "ok": False,
                    "error": "管理员账号名称须为 2–32 位字母、数字、下划线、点或短横线",
                }, None

            next_display = str(display_name if display_name is not None else state["display_name"]).strip() or next_user
            next_display = next_display[:40]

            salt_hex = state["password_salt"]
            hash_hex = state["password_hash"]
            if password is not None and str(password) != "":
                raw_pwd = str(password)
                if len(raw_pwd) < 6 or len(raw_pwd) > 128:
                    return 400, {"ok": False, "error": "管理员密码长度须在 6–128 位之间"}, None
                salt_hex, hash_hex = _hash_password(raw_pwd)

            if enabled and not hash_hex:
                return 400, {"ok": False, "error": "启用登录保护前必须设置管理员密码（至少 6 位）"}, None

            state["enabled"] = bool(enabled)
            state["username"] = next_user
            state["display_name"] = next_display
            state["password_salt"] = salt_hex
            state["password_hash"] = hash_hex
            self._save_raw(state)
            self._write_seal(enrolled=bool(enabled), username=next_user)

            new_tok: str | None = None
            if enabled:
                # 启用或改密后自动为当前操作者颁发全新会话令牌，避免把自己踢下线
                self._sessions.clear()
                new_tok = secrets.token_urlsafe(32)
                self._sessions[new_tok] = {"username": next_user, "exp": time.time() + SESSION_TTL_SECONDS}
            else:
                self._sessions.clear()

            return 200, {
                "ok": True,
                "enabled": state["enabled"],
                "authenticated": True,
                "username": state["username"],
                "display_name": state["display_name"],
                "role": state["role"],
                "message": "管理员账户与登录保护已更新" if state["enabled"] else "已关闭本地登录锁屏保护（恢复本机免登）",
            }, new_tok

    def login(self, *, username: str, password: str, vault=None, totp_code: str = "") -> tuple[int, dict[str, Any], str | None]:
        with self._lock:
            now = time.time()
            if now < self._lockout_until:
                rem = max(1, int(round(self._lockout_until - now)))
                return 429, {
                    "ok": False,
                    "code": "AUTH_LOCKED",
                    "error": f"密码连续错误次数过多，请 {rem} 秒后重试",
                    "lockout_remaining_sec": rem,
                }, None

            if self.is_tamper_locked():
                return 403, {"ok": False, "code": "AUTH_LOCKED"}, None
            state = self._load_raw()
            if not (state["enabled"] and state["password_hash"]):
                return 200, {
                    "ok": True,
                    "authenticated": True,
                    "username": state["username"],
                    "display_name": state["display_name"],
                }, None

            u_ok = hmac.compare_digest(str(username or "").strip().lower(), state["username"].lower())
            p_ok = _verify_password(str(password or ""), state["password_salt"], state["password_hash"])
            error = None
            if not (u_ok and p_ok):
                error = ("INVALID_CREDENTIALS", "管理员账号或密码不正确")
            elif vault is not None:
                try:
                    if vault.is_enrolled():
                        if not re.fullmatch(r"[0-9]{6}", totp_code):
                            error = ("MFA_REQUIRED", "请输入六位动态码")
                        elif vault.verify_totp_for_login(totp_code) is not True:
                            error = ("MFA_INVALID", "动态码无效或已使用")
                except Exception:
                    error = ("MFA_INVALID", "动态码无效或已使用")
            if error:
                self._failed_attempts += 1
                if self._failed_attempts >= MAX_FAILED_ATTEMPTS:
                    self._lockout_until = now + LOCKOUT_SECONDS
                    self._failed_attempts = 0
                    return 429, {
                        "ok": False,
                        "code": "AUTH_LOCKED",
                        "error": f"账号或密码连续错误达到上限，已临时锁定 {LOCKOUT_SECONDS} 秒",
                        "lockout_remaining_sec": LOCKOUT_SECONDS,
                    }, None
                return 401, {
                    "ok": False,
                    "code": error[0],
                    "error": error[1],
                    "remaining_attempts": max(0, MAX_FAILED_ATTEMPTS - self._failed_attempts),
                }, None

            self._failed_attempts = 0
            self._lockout_until = 0.0
            self._prune_sessions()
            tok = secrets.token_urlsafe(32)
            self._sessions[tok] = {"username": state["username"], "exp": now + SESSION_TTL_SECONDS}
            return 200, {
                "ok": True,
                "authenticated": True,
                "username": state["username"],
                "display_name": state["display_name"],
                "role": state["role"],
            }, tok

    def logout(self, token: str | None) -> dict[str, Any]:
        with self._lock:
            if token:
                self._sessions.pop(token, None)
            return {"ok": True, "authenticated": not self.is_enabled()}

    def reset_password_with_totp(
        self,
        *,
        username: str,
        totp_code: str,
        new_password: str,
        verify_totp_fn: Any,
    ) -> tuple[int, dict[str, Any], str | None]:
        """凭已绑定的 Authenticator 6 位动态验证码重置管理员密码（不可靠删文件绕过）。"""
        with self._lock:
            now = time.time()
            if now < self._lockout_until:
                rem = max(1, int(round(self._lockout_until - now)))
                return 429, {
                    "ok": False,
                    "code": "AUTH_LOCKED",
                    "error": f"连续校验失败次数过多，请 {rem} 秒后重试",
                }, None

            state = self._load_raw()
            seal = self._read_seal()
            expected_user = str(seal.get("username") or state["username"]).strip()
            if str(username or "").strip().lower() != expected_user.lower():
                return 400, {"ok": False, "error": "管理员账号名称不匹配，请核对当前管理员账号"}, None

            raw_pwd = str(new_password or "")
            if len(raw_pwd) < 6 or len(raw_pwd) > 128:
                return 400, {"ok": False, "error": "新管理员密码长度须在 6–128 位之间"}, None

            if not callable(verify_totp_fn):
                return 400, {"ok": False, "error": "当前未绑定身份验证器，仅可通过恢复出厂设置重置系统"}, None

            try:
                ok_mfa = bool(verify_totp_fn(str(totp_code or "").strip()))
            except Exception as err:  # noqa: BLE001
                self._failed_attempts += 1
                if self._failed_attempts >= MAX_FAILED_ATTEMPTS:
                    self._lockout_until = now + LOCKOUT_SECONDS
                    self._failed_attempts = 0
                    return 429, {
                        "ok": False,
                        "code": "AUTH_LOCKED",
                        "error": f"连续校验失败达到上限，已临时锁定 {LOCKOUT_SECONDS} 秒",
                        "lockout_remaining_sec": LOCKOUT_SECONDS,
                    }, None
                return 403, {"ok": False, "code": "TOTP_INVALID", "error": str(err)}, None

            if not ok_mfa:
                self._failed_attempts += 1
                if self._failed_attempts >= MAX_FAILED_ATTEMPTS:
                    self._lockout_until = now + LOCKOUT_SECONDS
                    self._failed_attempts = 0
                    return 429, {
                        "ok": False,
                        "code": "AUTH_LOCKED",
                        "error": f"连续校验失败达到上限，已临时锁定 {LOCKOUT_SECONDS} 秒",
                        "lockout_remaining_sec": LOCKOUT_SECONDS,
                    }, None
                return 403, {
                    "ok": False,
                    "code": "TOTP_INVALID",
                    "error": "Authenticator 6 位动态验证码无效",
                    "remaining_attempts": max(0, MAX_FAILED_ATTEMPTS - self._failed_attempts),
                }, None

            self._failed_attempts = 0
            self._lockout_until = 0.0
            salt_hex, hash_hex = _hash_password(raw_pwd)
            state["enabled"] = True
            state["username"] = expected_user
            state["display_name"] = state["display_name"] or expected_user
            state["password_salt"] = salt_hex
            state["password_hash"] = hash_hex
            self._save_raw(state)
            self._write_seal(enrolled=True, username=expected_user)

            self._sessions.clear()
            tok = secrets.token_urlsafe(32)
            self._sessions[tok] = {"username": expected_user, "exp": now + SESSION_TTL_SECONDS}
            return 200, {
                "ok": True,
                "authenticated": True,
                "username": expected_user,
                "display_name": state["display_name"],
                "message": "身份验证器校验通过，管理员密码已重置并自动登录",
            }, tok

    def factory_reset(
        self,
        *,
        confirm_phrase: str,
        wipe_paths: list[Path] | None = None,
        session_token: str | None = None,
        totp_code: str = "",
        recovery_key: str = "",
        verify_totp_fn: Any = None,
        verify_recovery_fn: Any = None,
        require_auth: bool = False,
        pre_wipe_hook: Any = None,
    ) -> tuple[int, dict[str, Any]]:
        """恢复出厂设置：当管理员锁启用且 require_auth=True 时，禁止未认证仅凭硬编码短语销毁金库与配置。"""
        with self._lock:
            now = time.time()
            if require_auth and self.is_enabled():
                authed = bool(session_token and self.is_authenticated(session_token))
                if not authed:
                    if now < self._lockout_until:
                        rem = max(1, int(round(self._lockout_until - now)))
                        return 429, {
                            "ok": False,
                            "code": "AUTH_LOCKED",
                            "error": f"连续校验失败次数过多，请 {rem} 秒后重试",
                            "lockout_remaining_sec": rem,
                        }
                    clean_totp = str(totp_code or "").strip()
                    clean_rk = str(recovery_key or "").strip()
                    attempted_factor = False
                    if clean_totp and callable(verify_totp_fn):
                        attempted_factor = True
                        try:
                            authed = bool(verify_totp_fn(clean_totp))
                        except Exception:  # noqa: BLE001
                            authed = False
                    if not authed and clean_rk and callable(verify_recovery_fn):
                        attempted_factor = True
                        try:
                            authed = bool(verify_recovery_fn(clean_rk))
                        except Exception:  # noqa: BLE001
                            authed = False
                    if not authed:
                        if attempted_factor:
                            self._failed_attempts += 1
                            if self._failed_attempts >= MAX_FAILED_ATTEMPTS:
                                self._lockout_until = now + LOCKOUT_SECONDS
                                self._failed_attempts = 0
                                return 429, {
                                    "ok": False,
                                    "code": "AUTH_LOCKED",
                                    "error": f"连续校验失败达到上限，已临时锁定 {LOCKOUT_SECONDS} 秒",
                                    "lockout_remaining_sec": LOCKOUT_SECONDS,
                                }
                        return 403, {
                            "ok": False,
                            "code": "FACTORY_RESET_AUTH_REQUIRED",
                            "error": "管理员登录保护已启用，恢复出厂设置必须提供有效管理员会话、TOTP 动态码或离线恢复密钥",
                        }

            if str(confirm_phrase or "").strip().upper() != FACTORY_RESET_PHRASE:
                return 400, {
                    "ok": False,
                    "code": "CONFIRM_PHRASE_MISMATCH",
                    "error": f"请准确输入确认短语 `{FACTORY_RESET_PHRASE}` 后再执行恢复出厂设置",
                }
            if callable(pre_wipe_hook):
                pre_wipe_hook()
            wiped: list[str] = []
            targets: list[Path] = [self.path, self.seal_path]
            for p in (wipe_paths or []):
                if p is not None:
                    targets.append(Path(p))
            for fp in targets:
                try:
                    if fp.is_file():
                        fp.unlink()
                        wiped.append(fp.name)
                except OSError:
                    pass
            self._sessions.clear()
            self._failed_attempts = 0
            self._lockout_until = 0.0
            return 200, {
                "ok": True,
                "enabled": False,
                "authenticated": True,
                "wiped_files": wiped,
                "message": "系统已恢复出厂设置：已彻底清空所有本机券商密钥、实盘金库、运行配置与管理员认证，现可重新初始化。",
            }

    def update_onboarding(
        self,
        *,
        completed: bool = True,
        launch_mode: str | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            state = self._load_raw()
            state["onboarding_completed"] = bool(completed)
            if launch_mode in {"zero_api", "broker_live"}:
                state["launch_mode"] = str(launch_mode)
            self._save_raw(state)
            return {
                "ok": True,
                "onboarding_completed": state["onboarding_completed"],
                "launch_mode": state["launch_mode"],
            }
