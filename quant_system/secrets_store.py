"""统一 Windows DPAPI 本机加密凭据管理。

所有敏感凭据（DeepSeek API Key、SEC User-Agent、嘉信凭据）只保存在
`%LOCALAPPDATA%\\AIQuant\\`，绝不以明文形式存放在项目代码目录中。
"""

from __future__ import annotations

import ctypes
import hashlib
import json
import os
import tempfile
from ctypes import wintypes
from pathlib import Path

STORE_PREFIX = b"AQS1"


class SecretStoreError(RuntimeError):
    """凭据读写或加解密失败。"""


class _DataBlob(ctypes.Structure):
    _fields_ = [
        ("cbData", wintypes.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_ubyte)),
    ]


def app_data_dir() -> Path:
    root = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(root) / "AIQuant"


def default_secrets_path() -> Path:
    return app_data_dir() / "app-secrets.dpapi"


def _dpapi(data: bytes, *, protect: bool) -> bytes:
    if os.name != "nt":
        raise SecretStoreError("DPAPI 加密存储仅支持 Windows 系统")
    source_buf = ctypes.create_string_buffer(data)
    source = _DataBlob(len(data), ctypes.cast(source_buf, ctypes.POINTER(ctypes.c_ubyte)))
    output = _DataBlob()
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    func = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    if protect:
        func.argtypes = [
            ctypes.POINTER(_DataBlob), wintypes.LPCWSTR, ctypes.POINTER(_DataBlob),
            ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_DataBlob),
        ]
    else:
        func.argtypes = [
            ctypes.POINTER(_DataBlob), ctypes.c_void_p,
            ctypes.POINTER(_DataBlob), ctypes.c_void_p, ctypes.c_void_p,
            wintypes.DWORD, ctypes.POINTER(_DataBlob),
        ]
    func.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    flags = 0x1  # CRYPTPROTECT_UI_FORBIDDEN
    if protect:
        ok = func(ctypes.byref(source), None, None, None, None, flags, ctypes.byref(output))
    else:
        ok = func(ctypes.byref(source), None, None, None, None, flags, ctypes.byref(output))
    if not ok:
        raise SecretStoreError(f"Windows DPAPI 操作失败，错误码 {ctypes.get_last_error()}")
    try:
        return ctypes.string_at(output.pbData, output.cbData)
    finally:
        kernel32.LocalFree(ctypes.cast(output.pbData, ctypes.c_void_p))


def _read_all(path: Path | None = None) -> dict[str, str]:
    target = default_secrets_path() if path is None else Path(path)
    if not target.exists():
        return {}
    try:
        blob = target.read_bytes()
    except OSError:
        raise SecretStoreError("无法读取加密凭据文件") from None
    if not blob.startswith(STORE_PREFIX):
        raise SecretStoreError("加密凭据文件格式无效")
    raw = _dpapi(blob[len(STORE_PREFIX):], protect=False)
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise SecretStoreError("加密凭据内容损坏") from None
    if not isinstance(payload, dict):
        raise SecretStoreError("加密凭据格式无效")
    return {str(k): str(v) for k, v in payload.items() if isinstance(v, str)}


def _write_all(values: dict[str, str], path: Path | None = None) -> None:
    target = default_secrets_path() if path is None else Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(values, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    encrypted = STORE_PREFIX + _dpapi(raw, protect=True)
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(dir=target.parent, prefix="aqs-", suffix=".tmp", delete=False) as fh:
            temporary = Path(fh.name)
            fh.write(encrypted)
        os.replace(temporary, target)
    except OSError:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
        raise SecretStoreError("无法安全写入加密凭据文件") from None


def get_secret(name: str, *, env_var: str | None = None, path: Path | None = None) -> str:
    """按优先级读取密钥：DPAPI 加密存储 > 环境变量。"""
    try:
        values = _read_all(path)
        stored = values.get(name, "").strip()
        if stored:
            return stored
    except SecretStoreError:
        pass
    if env_var:
        return os.environ.get(env_var, "").strip()
    return ""


def set_secret(name: str, value: str, *, path: Path | None = None) -> None:
    cleaned = str(value or "").strip()
    if not cleaned:
        raise SecretStoreError(f"凭据 {name} 不能为空")
    values = _read_all(path)
    values[name] = cleaned
    _write_all(values, path)


def has_secret(name: str, *, env_var: str | None = None, path: Path | None = None) -> bool:
    return bool(get_secret(name, env_var=env_var, path=path))


def migrate_plaintext_file(
    plaintext_path: Path,
    secret_name: str,
    *,
    store_path: Path | None = None,
    delete_plaintext: bool = True,
) -> bool:
    """将工作区明文密钥文件迁移至 DPAPI 加密存储，校验哈希一致后再删除明文。"""
    if not plaintext_path.is_file():
        return False
    raw_value = plaintext_path.read_text(encoding="utf-8").strip()
    if not raw_value:
        return False
    expected_hash = hashlib.sha256(raw_value.encode("utf-8")).hexdigest()
    set_secret(secret_name, raw_value, path=store_path)
    verified = get_secret(secret_name, path=store_path)
    if hashlib.sha256(verified.encode("utf-8")).hexdigest() != expected_hash:
        raise SecretStoreError("迁移校验失败，已保留原文件")
    if delete_plaintext:
        plaintext_path.unlink()
    return True
