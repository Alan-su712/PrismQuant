"""嘉信 OAuth 本机授权与 Windows 用户级加密存储。"""

from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import warnings
from pathlib import Path

from quant_system.io_utils import FileLock
from quant_system.secrets_store import SecretStoreError, _dpapi

CALLBACK_URL = "https://127.0.0.1"
STORE_PREFIX = b"QAX1"
LOCAL_APP_DATA = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
STORE_DIR = Path(LOCAL_APP_DATA) / "AIQuant"
STORE_PATH = STORE_DIR / "schwab-oauth.dpapi"


class SchwabOAuthError(RuntimeError):
    pass


_CLIENT = None
_CLIENT_STORE_MTIME_NS: int | None = None
_CLIENT_PROXY_SIG: tuple[tuple[str, str], ...] | None = None
_CACHED_ACCOUNT_HASH: str | None = None
_WARMUP_STARTED = False
_CLIENT_LOCK = threading.RLock()
_STORE_LOCK = threading.RLock()


def is_client_warm() -> bool:
    """检查嘉信底层 httpx 长连接会话是否已在当前进程完成构建。"""
    with _CLIENT_LOCK:
        return _CLIENT is not None


def get_cached_account_hash() -> str | None:
    with _CLIENT_LOCK:
        return _CACHED_ACCOUNT_HASH


def set_cached_account_hash(account_hash: str) -> None:
    clean = str(account_hash or "").strip()
    if not clean:
        return
    with _CLIENT_LOCK:
        global _CACHED_ACCOUNT_HASH
        _CACHED_ACCOUNT_HASH = clean


def warmup_client_async() -> bool:
    """后台静默预热嘉信 OAuth 客户端与跨太平洋 TLS 长连接池，消除首次操作 1.5–2.2s 冷启动。"""
    global _WARMUP_STARTED
    with _CLIENT_LOCK:
        if _WARMUP_STARTED or _CLIENT is not None:
            return False
        if not ready():
            return False
        _WARMUP_STARTED = True

    def _bg() -> None:
        try:
            cli = client()
            # 极轻量 $0 只读报价预握手，把 TCP + TLS 1.3 + 可能的 Token 续期提前消化在后台
            cli.get_quotes(["SPY"])
        except Exception:  # noqa: BLE001
            pass

    threading.Thread(target=_bg, name="prism-schwab-warmup", daemon=True).start()
    return True


def _current_proxy_map() -> dict[str, str]:
    try:
        from quant_system.venues.base import _resolve_live_proxies

        return _resolve_live_proxies("https://api.schwabapi.com")
    except Exception:  # noqa: BLE001
        return {}


def _sync_proxy_env_for_httpx(proxies: dict[str, str]) -> None:
    """将最新解析出的代理同步到进程环境变量，确保新建的 schwab-py httpx 会话立刻感知最新系统/自定义代理。"""
    http_p = str(proxies.get("http") or "").strip()
    https_p = str(proxies.get("https") or http_p).strip()
    if http_p:
        os.environ["HTTP_PROXY"] = http_p
    else:
        os.environ.pop("HTTP_PROXY", None)
    if https_p:
        os.environ["HTTPS_PROXY"] = https_p
    else:
        os.environ.pop("HTTPS_PROXY", None)
    no_proxy = str(os.environ.get("NO_PROXY") or "").strip()
    if "127.0.0.1" not in no_proxy or "localhost" not in no_proxy:
        parts = [p for p in no_proxy.split(",") if p.strip()]
        for local_host in ("localhost", "127.0.0.1", "::1"):
            if local_host not in parts:
                parts.append(local_host)
        os.environ["NO_PROXY"] = ",".join(parts)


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
    except (UnicodeDecodeError, json.JSONDecodeError, SecretStoreError, SchwabOAuthError):
        raise SchwabOAuthError("无法解密本机嘉信凭据；请重新连接嘉信") from None
    if not isinstance(value, dict):
        raise SchwabOAuthError("本机嘉信凭据格式无效")
    return value


def _write_store(value: dict, path: Path | None = None) -> None:
    target = STORE_PATH if path is None else Path(path)
    directory = STORE_DIR if path is None else target.parent
    temporary: Path | None = None
    with FileLock(target.with_suffix(".lock")):
        try:
            directory.mkdir(parents=True, exist_ok=True)
            payload = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            encrypted = STORE_PREFIX + _dpapi(payload, protect=True)
            with tempfile.NamedTemporaryFile(dir=directory, prefix="schwab-", suffix=".tmp", delete=False) as handle:
                temporary = Path(handle.name)
                handle.write(encrypted)
                handle.flush()
                os.fsync(handle.fileno())
            last_err: OSError | None = None
            for attempt in range(5):
                try:
                    os.replace(temporary, target)
                    temporary = None
                    break
                except PermissionError as err:
                    last_err = err
                    if attempt < 4:
                        time.sleep(0.015 * (attempt + 1))
                except OSError as err:
                    last_err = err
                    break
            if last_err is not None and temporary is not None:
                raise last_err
        except (OSError, SecretStoreError):
            if temporary is not None:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass
            raise SchwabOAuthError("无法安全保存本机嘉信凭据") from None


def has_app_credentials() -> bool:
    try:
        value = _read_store()
    except SchwabOAuthError:
        return False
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
    global _CLIENT, _CLIENT_STORE_MTIME_NS, _CLIENT_PROXY_SIG, _CACHED_ACCOUNT_HASH, _WARMUP_STARTED
    with _CLIENT_LOCK:
        old = _CLIENT
        _CLIENT = None
        _CLIENT_STORE_MTIME_NS = None
        _CLIENT_PROXY_SIG = None
        _CACHED_ACCOUNT_HASH = None
        _WARMUP_STARTED = False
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
    global _CLIENT, _CLIENT_STORE_MTIME_NS, _CLIENT_PROXY_SIG
    old = None
    with _CLIENT_LOCK:
        mtime = _store_mtime_ns()
        proxy_map = _current_proxy_map()
        proxy_sig = tuple(sorted((k, v) for k, v in proxy_map.items() if k in {"http", "https"}))
        if _CLIENT is not None and mtime == _CLIENT_STORE_MTIME_NS and proxy_sig == _CLIENT_PROXY_SIG:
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
            if current_token == raw_token and proxy_sig == _CLIENT_PROXY_SIG:
                _CLIENT_STORE_MTIME_NS = mtime
                return _CLIENT
            old = _CLIENT
            _CLIENT = None
            _CACHED_ACCOUNT_HASH = None
        _sync_proxy_env_for_httpx(proxy_map)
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
        _CLIENT_PROXY_SIG = proxy_sig
        result = _CLIENT
    if old is not None:
        session = getattr(old, "session", None)
        if session is not None and hasattr(session, "close"):
            try:
                session.close()
            except Exception:  # noqa: BLE001
                pass
    return result
