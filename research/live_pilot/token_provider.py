"""试点期间唯一允许读改写令牌文件的模块。

刷新只打 OAuth 令牌端点。本模块不导入下单代码。
测试必须传入临时目录里的假存储，真实 dpapi 文件会被拒绝且不会打开。
"""

from __future__ import annotations

import json
import msvcrt
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

TOKEN_URL = "https://api.schwabapi.com/v1/oauth/token"
REAUTH_HINT = "需要由本人运行 python console\\connect_schwab.py 重新授权"
_LOCK_WAIT_SECONDS = 0.05


class TokenError(RuntimeError):
    def __init__(self, category: str, message: str):
        self.category = category
        super().__init__(message)


class AuthRevoked(TokenError):
    def __init__(self, message: str = "refresh 过期或授权被撤销"):
        super().__init__("auth", message)


class NetworkFailure(TokenError):
    def __init__(self, message: str = "网络失败"):
        super().__init__("network", message)


class LockTimeout(TokenError):
    def __init__(self, message: str = "锁超时"):
        super().__init__("lock_timeout", message)


def real_store_path() -> Path:
    root = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(root) / "AIQuant" / "schwab-oauth.dpapi"


def _reject_real_store(path: Path) -> None:
    if path.resolve() == real_store_path().resolve():
        raise TokenError("other", "拒绝：不打开本机真实令牌文件")


def _parse_time(value: str) -> datetime:
    text = str(value)
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _redact(text: str, secrets: list[str]) -> str:
    cleaned = str(text)
    for secret in secrets:
        if secret:
            cleaned = cleaned.replace(secret, "[已隐藏]")
    return cleaned


def _append_jsonl(path: Path, record: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")


def _pending_reauth(path: Path) -> bool:
    if not path.exists():
        return False
    pending = False
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        if row.get("record") == "failure" and row.get("category") == "auth":
            pending = True
        elif row.get("record") == "success":
            pending = False
    return pending


class _FileLock:
    """跨进程字节锁。等到超时只失败一次，不另起一轮。"""

    def __init__(self, path: Path, timeout_seconds: float):
        self.path = path
        self.timeout_seconds = timeout_seconds
        self._handle = None

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = open(self.path, "a+b")
        try:
            if handle.seek(0, os.SEEK_END) == 0:
                handle.write(b"\0")
                handle.flush()
            handle.seek(0)
            deadline = time.monotonic() + self.timeout_seconds
            while True:
                try:
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    self._handle = handle
                    return self
                except OSError:
                    if time.monotonic() >= deadline:
                        raise LockTimeout()
                    time.sleep(_LOCK_WAIT_SECONDS)
        except BaseException:
            handle.close()
            raise

    def __exit__(self, exc_type, exc, tb):
        handle = self._handle
        self._handle = None
        if handle is None:
            return False
        try:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        finally:
            handle.close()
        return False


def _expires_text(value) -> str:
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(float(value), timezone.utc).isoformat()
    if isinstance(value, str) and value:
        return value
    return "1970-01-01T00:00:00+00:00"


def _unwrap_token(token: dict | None) -> dict:
    if not isinstance(token, dict):
        return {}
    nested = token.get("token")
    if isinstance(nested, dict) and nested.get("access_token"):
        return nested
    return token


def _read_store(path: Path) -> dict:
    if not path.exists():
        raise TokenError("other", "令牌存储不存在")
    blob = path.read_bytes()
    if blob.startswith(b"QAX1"):
        oauth = __import__("schwab_oauth")
        value = oauth._read_store(path)
        raw = _unwrap_token(value.get("token") if isinstance(value, dict) else None)
        return {
            "access_token": str(raw.get("access_token") or ""),
            "refresh_token": str(raw.get("refresh_token") or ""),
            "expires_at": _expires_text(raw.get("expires_at")),
            "_oauth_value": value if isinstance(value, dict) else {},
        }
    data = json.loads(blob.decode("utf-8"))
    if not isinstance(data, dict):
        raise TokenError("other", "令牌存储不是对象")
    return data


def _save_store(path: Path, data: dict) -> None:
    envelope = data.get("_oauth_value")
    if isinstance(envelope, dict):
        oauth = __import__("schwab_oauth")
        updated = dict(envelope)
        current = updated.get("token")
        raw = dict(_unwrap_token(current if isinstance(current, dict) else None))
        raw["access_token"] = data.get("access_token")
        raw["refresh_token"] = data.get("refresh_token")
        raw["expires_at"] = data.get("expires_at")
        if isinstance(current, dict) and isinstance(current.get("token"), dict) and current.get("token", {}).get("access_token"):
            nested = dict(current)
            nested["token"] = raw
            updated["token"] = nested
        else:
            updated["token"] = raw
        oauth._write_store(updated, path)
        return
    _atomic_write(path, {
        "access_token": data.get("access_token"),
        "refresh_token": data.get("refresh_token"),
        "expires_at": data.get("expires_at"),
    })


def _atomic_write(path: Path, data: dict) -> None:
    payload = json.dumps(data, ensure_ascii=False, sort_keys=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(payload, encoding="utf-8")
    os.replace(temporary, path)


def _secrets_of(data: dict) -> list[str]:
    values = []
    for key in ("access_token", "refresh_token", "id_token"):
        value = data.get(key)
        if isinstance(value, str) and value:
            values.append(value)
    return values


def _record(log_path: Path, *, record: str, category: str, now: datetime, secrets: list[str]) -> None:
    _append_jsonl(log_path, {
        "record": record,
        "category": category,
        "time": now.isoformat(),
        "message": _redact(REAUTH_HINT if category == "auth" or record == "success" else category, secrets),
    })


def _allowed_token_url(token_url: str) -> str:
    if token_url == TOKEN_URL:
        return token_url
    parsed = urllib.parse.urlparse(token_url)
    if parsed.scheme == "http" and parsed.hostname == "127.0.0.1":
        return token_url
    raise TokenError("other", "令牌端点主机必须是 api.schwabapi.com")


def oauth_refresh(
    refresh_token: str,
    client_id: str,
    client_secret: str,
    token_url: str = TOKEN_URL,
) -> dict:
    """只用于真的重新授权之后。默认主机是 api.schwabapi.com。"""
    body = urllib.parse.urlencode({
        "grant_type": "refresh_token",
        "refresh_token": refresh_token,
    }).encode("utf-8")
    request = urllib.request.Request(
        _allowed_token_url(token_url),
        data=body,
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "Authorization": "Basic " + _basic(client_id, client_secret),
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            payload = json.load(response)
    except urllib.error.HTTPError as error:
        if error.code in {400, 401}:
            raise AuthRevoked() from None
        raise NetworkFailure(f"HTTP {error.code}") from None
    except urllib.error.URLError:
        raise NetworkFailure() from None
    if not isinstance(payload, dict) or not payload.get("access_token"):
        raise AuthRevoked()
    return payload


def _basic(client_id: str, client_secret: str) -> str:
    import base64
    raw = f"{client_id}:{client_secret}".encode("utf-8")
    return base64.b64encode(raw).decode("ascii")


def get_access_token(
    store_path: Path,
    *,
    refresh,
    now: datetime,
    log_path: Path,
    lock_timeout_seconds: float = 5.0,
    allow_real: bool = False,
) -> str:
    """未过期直接返回。过期则在锁内刷新并原子写回。锁超时不重试、不写文件。"""
    if not allow_real:
        _reject_real_store(store_path)
        _reject_real_store(log_path)
    try:
        with _FileLock(store_path.with_name(store_path.name + ".lock"), lock_timeout_seconds):
            return _get_under_lock(store_path, refresh=refresh, now=now, log_path=log_path)
    except LockTimeout as error:
        _record(log_path, record="failure", category="lock_timeout", now=now, secrets=[])
        raise error


def _get_under_lock(store_path: Path, *, refresh, now: datetime, log_path: Path) -> str:
    data = _read_store(store_path)
    secrets = _secrets_of(data)
    expires_at = _parse_time(str(data.get("expires_at") or "1970-01-01T00:00:00+00:00"))
    if expires_at > now and data.get("access_token"):
        _maybe_success(log_path, now, secrets)
        return str(data["access_token"])

    last_error: TokenError | None = None
    for attempt in (1, 2):
        try:
            fresh = refresh(str(data.get("refresh_token") or ""), now)
        except AuthRevoked as error:
            last_error = error
        except NetworkFailure as error:
            last_error = error
        except TokenError as error:
            last_error = error
        except Exception as error:
            last_error = TokenError("other", type(error).__name__)
        else:
            if not isinstance(fresh, dict) or not fresh.get("access_token"):
                last_error = TokenError("other", "刷新结果无效")
            else:
                updated = dict(data)
                updated["access_token"] = str(fresh["access_token"])
                if fresh.get("refresh_token"):
                    updated["refresh_token"] = str(fresh["refresh_token"])
                updated["expires_at"] = str(fresh.get("expires_at"))
                _save_store(store_path, updated)
                _maybe_success(log_path, now, secrets + _secrets_of(updated))
                return str(updated["access_token"])
        if attempt == 2 or (last_error is not None and last_error.category == "lock_timeout"):
            break
    assert last_error is not None
    category = last_error.category if last_error.category in {"auth", "network", "lock_timeout", "other"} else "other"
    _record(log_path, record="failure", category=category, now=now, secrets=secrets)
    raise TokenError(category, _redact(str(last_error), secrets))


def _maybe_success(log_path: Path, now: datetime, secrets: list[str]) -> None:
    if _pending_reauth(log_path):
        _record(log_path, record="success", category="ok", now=now, secrets=secrets)


def main(argv: list[str] | None = None) -> int:
    print(REAUTH_HINT)
    print("拒绝运行：确认栏不是「是」，且本入口不读取真实令牌文件。")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
