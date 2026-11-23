"""嘉信 OAuth 本机授权与 Windows 用户级加密存储。"""

from __future__ import annotations

import ctypes
import json
import os
import tempfile
import threading
import warnings
from pathlib import Path
from ctypes import wintypes

CALLBACK_URL = "https://127.0.0.1"
STORE_PREFIX = b"QAX1"
LOCAL_APP_DATA = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
STORE_DIR = Path(LOCAL_APP_DATA) / "AIQuant"
STORE_PATH = STORE_DIR / "schwab-oauth.dpapi"


class SchwabOAuthError(RuntimeError):
    pass


class _DataBlob(ctypes.Structure):
    _fields_ = [
        ("cbData", wintypes.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_ubyte)),
    ]


_CLIENT = None
_CLIENT_STORE_MTIME_NS: int | None = None
_CLIENT_LOCK = threading.RLock()
_STORE_LOCK = threading.RLock()


def _dpapi(data: bytes, protect: bool) -> bytes:
    if os.name != "nt":
        raise SchwabOAuthError("嘉信凭据加密存储仅支持 Windows")
    source_buffer = ctypes.create_string_buffer(data)
    source = _DataBlob(len(data), ctypes.cast(source_buffer, ctypes.POINTER(ctypes.c_ubyte)))
    output = _DataBlob()
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    function = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    if protect:
        function.argtypes = [
            ctypes.POINTER(_DataBlob), wintypes.LPCWSTR, ctypes.POINTER(_DataBlob),
            ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_DataBlob),
        ]
    else:
        function.argtypes = [
            ctypes.POINTER(_DataBlob), ctypes.c_void_p,
            ctypes.POINTER(_DataBlob), ctypes.c_void_p, ctypes.c_void_p,
            wintypes.DWORD, ctypes.POINTER(_DataBlob),
        ]
    function.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    flags = 0x1  # 禁止系统弹出加密界面
    if protect:
        ok = function(ctypes.byref(source), None, None, None, None, flags, ctypes.byref(output))
    else:
        ok = function(
            ctypes.byref(source), None, None, None, None,
            flags, ctypes.byref(output),
        )
    if not ok:
        raise SchwabOAuthError(f"Windows 凭据保护失败，系统错误码 {ctypes.get_last_error()}")
    try:
        return ctypes.string_at(output.pbData, output.cbData)
    finally:
        kernel32.LocalFree(ctypes.cast(output.pbData, ctypes.c_void_p))


def _read_store(path: Path | None = None) -> dict:
    target = STORE_PATH if path is None else Path(path)
    try:
        encrypted = target.read_bytes()
    except FileNotFoundError:
        return {}
    except OSError:
        raise SchwabOAuthError("无法读取本机嘉信凭据") from None
    if not encrypted.startswith(STORE_PREFIX):
        raise SchwabOAuthError("本机嘉信凭据文件格式无效")
    try:
        value = json.loads(_dpapi(encrypted[len(STORE_PREFIX):], protect=False))
    except (UnicodeDecodeError, json.JSONDecodeError, SchwabOAuthError):
        raise SchwabOAuthError("无法解密本机嘉信凭据；请重新连接嘉信") from None
    if not isinstance(value, dict):
        raise SchwabOAuthError("本机嘉信凭据格式无效")
    return value


def _write_store(value: dict, path: Path | None = None) -> None:
    target = STORE_PATH if path is None else Path(path)
    directory = STORE_DIR if path is None else target.parent
    try:
        directory.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        encrypted = STORE_PREFIX + _dpapi(payload, protect=True)
        with tempfile.NamedTemporaryFile(dir=directory, prefix="schwab-", suffix=".tmp", delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(encrypted)
        os.replace(temporary, target)
    except OSError:
        try:
            temporary.unlink(missing_ok=True)
        except (OSError, UnboundLocalError):
            pass
        raise SchwabOAuthError("无法安全保存本机嘉信凭据") from None


def has_app_credentials() -> bool:
    value = _read_store()
    return bool(value.get("client_id") and value.get("client_secret"))


def app_credentials() -> tuple[str, str]:
    value = _read_store()
    client_id = value.get("client_id")
    client_secret = value.get("client_secret")
    if not client_id or not client_secret:
        raise SchwabOAuthError("尚未保存嘉信应用凭据")
    return client_id, client_secret


def save_app_credentials(client_id: str, client_secret: str) -> None:
    global _CLIENT
    client_id = client_id.strip()
    client_secret = client_secret.strip()
    if not client_id or not client_secret:
        raise SchwabOAuthError("Client ID 和 Client Secret 都不能为空")
    with _STORE_LOCK:
        value = _read_store()
        if value.get("client_id") != client_id or value.get("client_secret") != client_secret:
            value.pop("token", None)
        value["client_id"] = client_id
        value["client_secret"] = client_secret
        _write_store(value)
    reset_client()


def save_token(token: dict, *args, **kwargs) -> None:
    path = kwargs.get("store_path")
    raw_token = token.get("token") if isinstance(token, dict) else None
    if not isinstance(raw_token, dict):
        raw_token = token
    if not isinstance(raw_token, dict) or not raw_token.get("access_token"):
        raise SchwabOAuthError("嘉信未返回有效访问令牌")
    with _STORE_LOCK:
        value = _read_store(path)
        if not value.get("client_id") or not value.get("client_secret"):
            raise SchwabOAuthError("尚未保存嘉信应用凭据")
        value["token"] = token
        _write_store(value, path)


def _read_token(path: Path | None = None) -> dict:
    token = _read_store(path).get("token")
    raw_token = token.get("token") if isinstance(token, dict) else None
    if not isinstance(raw_token, dict):
        raw_token = token
    if not isinstance(raw_token, dict) or not raw_token.get("access_token"):
        raise SchwabOAuthError("尚未完成嘉信授权，请先运行本机授权入口")
    return token


def ready() -> bool:
    try:
        _read_token()
        return True
    except SchwabOAuthError:
        return False


def reset_client() -> None:
    """丢弃并关闭缓存的 httpx OAuth 会话，避免代理切换/网络抖动后连接池永久卡死 ConnectError。"""
    global _CLIENT, _CLIENT_STORE_MTIME_NS
    with _CLIENT_LOCK:
        old = _CLIENT
        _CLIENT = None
        _CLIENT_STORE_MTIME_NS = None
    if old is not None:
        session = getattr(old, "session", None)
        if session is not None and hasattr(session, "close"):
            try:
                session.close()
            except Exception:  # noqa: BLE001
                pass


def _store_mtime_ns() -> int | None:
    try:
        return STORE_PATH.stat().st_mtime_ns
    except OSError:
        return None


def client():
    global _CLIENT, _CLIENT_STORE_MTIME_NS
    old = None
    with _CLIENT_LOCK:
        mtime = _store_mtime_ns()
        if _CLIENT is not None and mtime == _CLIENT_STORE_MTIME_NS:
            return _CLIENT
        value = _read_store()
        client_id = value.get("client_id")
        client_secret = value.get("client_secret")
        if not client_id or not client_secret:
            raise SchwabOAuthError("尚未保存嘉信应用凭据")
        stored_token = _read_token()
        raw_token = stored_token.get("token", stored_token)
        if _CLIENT is not None:
            current_token = getattr(getattr(_CLIENT, "session", None), "token", None)
            if current_token == raw_token:
                _CLIENT_STORE_MTIME_NS = mtime
                return _CLIENT
            old = _CLIENT
            _CLIENT = None
        try:
            with warnings.catch_warnings():
                warnings.filterwarnings(
                    "ignore",
                    message=r"The httpx module is deprecated; please use httpx2 instead\.",
                    category=Warning,
                )
                warnings.filterwarnings(
                    "ignore",
                    message=r"schwab-py 2\.0 is coming.*",
                    category=Warning,
                )
                from schwab.auth import client_from_access_functions
        except ImportError:
            raise SchwabOAuthError("缺少嘉信 OAuth 组件，请先安装项目依赖") from None
        _CLIENT = client_from_access_functions(
            client_id,
            client_secret,
            _read_token,
            save_token,
            enforce_enums=False,
        )
        _CLIENT_STORE_MTIME_NS = mtime
        result = _CLIENT
    if old is not None:
        session = getattr(old, "session", None)
        if session is not None and hasattr(session, "close"):
            try:
                session.close()
            except Exception:  # noqa: BLE001
                pass
    return result
