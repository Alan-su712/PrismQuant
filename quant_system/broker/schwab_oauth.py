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
from quant_system.secrets_store import SecretStoreError, _dpapi, app_data_dir

CALLBACK_URL = "https://127.0.0.1"
STORE_PREFIX = b"QAX1"
LOCAL_APP_DATA = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
STORE_DIR = Path(LOCAL_APP_DATA) / "AIQuant"
STORE_PATH = STORE_DIR / "schwab-oauth.dpapi"
_INITIAL_STORE_PATH = STORE_PATH


def resolve_store_path(path: Path | None = None) -> Path:
    """动态解析嘉信 OAuth 凭据路径：显式 path > 单测 monkeypatch STORE_PATH > secrets_store.app_data_dir()。"""
    if path is not None:
        return Path(path)
    if STORE_PATH != _INITIAL_STORE_PATH:
        return Path(STORE_PATH)
    return app_data_dir() / "schwab-oauth.dpapi"


class SchwabOAuthError(RuntimeError):
    pass


_CLIENT = None
_CLIENT_STORE_MTIME_NS: int | None = None
_CLIENT_STORE_PATH: str | None = None
_CLIENT_PROXY_SIG: tuple[tuple[str, str], ...] | None = None
_CACHED_ACCOUNT_HASH: str | None = None
_WARMUP_STARTED = False
_LAST_SCHWAB_ACTIVITY_TS: float = 0.0
_EDGE_IP_LOCK = threading.Lock()
_FASTEST_EDGE_IP: str | None = None
_FASTEST_EDGE_TS: float = 0.0
_CLIENT_LOCK = threading.RLock()
_STORE_LOCK = threading.RLock()

_SCHWAB_API_HOST = "api.schwabapi.com"
_SCHWAB_KEEPALIVE_EXPIRY = 90.0
_SCHWAB_KEEPALIVE_INTERVAL = 22.0


def _is_valid_public_ipv4(ip: str) -> bool:
    parts = str(ip or "").strip().split(".")
    if len(parts) != 4:
        return False
    try:
        nums = [int(p) for p in parts]
    except ValueError:
        return False
    if any(n < 0 or n > 255 for n in nums):
        return False
    # 排除回环、内网、以及代理 TUN Fake-IP (198.18.0.0/15)
    if nums[0] in {0, 10, 127}:
        return False
    if nums[0] == 172 and 16 <= nums[1] <= 31:
        return False
    if nums[0] == 192 and nums[1] == 168:
        return False
    if nums[0] == 198 and nums[1] in {18, 19}:
        return False
    return True


def _discover_fastest_schwab_edge_ip(*, force: bool = False) -> str | None:
    """通过官方 DoH 并发探测就近 Akamai 边缘 IP（严格校验 api.schwabapi.com TLS 证书），绕开代理 TUN 绕路。"""
    global _FASTEST_EDGE_IP, _FASTEST_EDGE_TS
    from quant_system.net.market_proxy import market_proxy
    if market_proxy():
        return None
    now = time.monotonic()
    with _EDGE_IP_LOCK:
        if not force and _FASTEST_EDGE_IP and (now - _FASTEST_EDGE_TS) < 1800.0:
            return _FASTEST_EDGE_IP

    try:
        import concurrent.futures
        import socket
        import ssl
        import httpx
    except ImportError:
        return None

    candidates: list[str] = []
    try:
        with httpx.Client(trust_env=False, timeout=2.5) as c:
            resp = c.get(f"https://223.5.5.5/resolve?name={_SCHWAB_API_HOST}&type=A")
            if resp.status_code == 200:
                for row in (resp.json().get("Answer") or []):
                    if row.get("type") == 1:
                        ip = str(row.get("data") or "").strip()
                        if _is_valid_public_ipv4(ip) and ip not in candidates:
                            candidates.append(ip)
    except Exception:  # noqa: BLE001
        return None

    if not candidates:
        return None

    def _probe_ip(ip: str) -> tuple[float, str] | None:
        try:
            t0 = time.perf_counter()
            s = socket.create_connection((ip, 443), timeout=2.5)
            try:
                s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                ctx = ssl.create_default_context()
                with ctx.wrap_socket(s, server_hostname=_SCHWAB_API_HOST):
                    dt_ms = (time.perf_counter() - t0) * 1000.0
                    return (dt_ms, ip)
            finally:
                try:
                    s.close()
                except OSError:
                    pass
        except Exception:  # noqa: BLE001
            return None

    best: tuple[float, str] | None = None
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, len(candidates))) as ex:
        for res in ex.map(_probe_ip, candidates[:4]):
            if res is not None and (best is None or res[0] < best[0]):
                best = res

    # 仅当就近边缘 IP 握手明显快于绕路（< 350ms）时启用
    chosen = best[1] if (best is not None and best[0] < 350.0) else None
    with _EDGE_IP_LOCK:
        _FASTEST_EDGE_IP = chosen
        _FASTEST_EDGE_TS = time.monotonic()
    return chosen


def _has_explicit_user_proxy() -> bool:
    from quant_system.net.market_proxy import market_proxy
    if market_proxy():
        return True
    try:
        from quant_system.runtime_config import load_runtime_config

        return bool(str(load_runtime_config().http_proxy_url or "").strip())
    except Exception:  # noqa: BLE001
        return False


def _build_schwab_low_latency_transport(proxy_url: str | None, *, allow_edge_direct: bool = True):
    """构建嘉信专用低延迟 httpx Transport：90s Keep-Alive 长连接池 + 最快就近 Akamai 边缘直连 + 异常无缝回退。"""
    import httpx

    limits = httpx.Limits(
        max_connections=32,
        max_keepalive_connections=16,
        keepalive_expiry=_SCHWAB_KEEPALIVE_EXPIRY,
    )

    class SchwabEdgeHTTPTransport(httpx.BaseTransport):
        def __init__(self) -> None:
            self.keepalive_expiry = _SCHWAB_KEEPALIVE_EXPIRY
            self.allow_edge_direct = bool(allow_edge_direct)
            self.edge_hits = 0
            self.fallback_hits = 0
            self._edge_transport = httpx.HTTPTransport(limits=limits)
            self._fallback_transport = httpx.HTTPTransport(
                proxy=proxy_url if proxy_url else None,
                limits=limits,
            )

        def _get_edge_ip(self) -> str | None:
            if not self.allow_edge_direct:
                return None
            with _EDGE_IP_LOCK:
                return _FASTEST_EDGE_IP

        def handle_request(self, request: httpx.Request) -> httpx.Response:
            global _LAST_SCHWAB_ACTIVITY_TS, _FASTEST_EDGE_IP
            _LAST_SCHWAB_ACTIVITY_TS = time.monotonic()
            from quant_system.net.market_proxy import market_proxy
            pin = market_proxy()
            if pin and proxy_url != pin:
                raise httpx.ConnectError("行情代理已切换", request=request)
            edge_ip = None if pin else self._get_edge_ip()
            if edge_ip and request.url.host == _SCHWAB_API_HOST and request.url.scheme == "https":
                edge_url = request.url.copy_with(host=edge_ip)
                headers = request.headers.copy()
                headers["host"] = _SCHWAB_API_HOST
                exts = dict(request.extensions or {})
                exts["sni_hostname"] = _SCHWAB_API_HOST
                edge_req = httpx.Request(
                    method=request.method,
                    url=edge_url,
                    headers=headers,
                    stream=request.stream,
                    extensions=exts,
                )
                try:
                    self.edge_hits += 1
                    return self._edge_transport.handle_request(edge_req)
                except httpx.TransportError as err:
                    # 边缘 IP 失效时立即清缓存；仅对幂等请求或建连前 ConnectError 安全回退默认链路，绝不重放已发出的下单
                    with _EDGE_IP_LOCK:
                        if _FASTEST_EDGE_IP == edge_ip:
                            _FASTEST_EDGE_IP = None
                    is_idempotent = request.method.upper() in {"GET", "HEAD", "OPTIONS"}
                    if is_idempotent or isinstance(err, (httpx.ConnectError, httpx.ConnectTimeout)):
                        self.fallback_hits += 1
                        return self._fallback_transport.handle_request(request)
                    raise
            self.fallback_hits += 1
            response = self._fallback_transport.handle_request(request)
            if pin and request.method in {"GET", "HEAD"} and pin != market_proxy():
                response.close()
                raise httpx.ReadError("行情代理已切换", request=request)
            return response

        def close(self) -> None:
            for tr in (self._edge_transport, self._fallback_transport):
                try:
                    tr.close()
                except Exception:  # noqa: BLE001
                    pass

    return SchwabEdgeHTTPTransport()


def _install_low_latency_transport(schwab_client: object, proxy_map: dict[str, str]) -> None:
    """升级 schwab-py 默认 5 秒即断的 httpx 连接池至 90s Keep-Alive + 就近边缘路由（同步清掉 _mounts 里的旧代理传输器）。"""
    from quant_system.net.market_proxy import market_proxy
    pin = market_proxy()
    try:
        import httpx
    except ImportError:
        if pin:
            raise SchwabOAuthError("无法启用指定行情代理") from None
        return
    session = getattr(schwab_client, "session", None)
    old_tr = getattr(session, "_transport", None)
    if not isinstance(old_tr, httpx.BaseTransport):
        if pin:
            raise SchwabOAuthError("当前嘉信客户端不支持指定行情代理")
        return
    proxy_url = str(proxy_map.get("https") or proxy_map.get("http") or "").strip() or None
    if pin and proxy_url != pin:
        raise SchwabOAuthError("行情代理已切换")
    allow_edge = not _has_explicit_user_proxy()
    new_tr = _build_schwab_low_latency_transport(proxy_url, allow_edge_direct=allow_edge)
    old_mounts = getattr(session, "_mounts", None)
    session._transport = new_tr
    if isinstance(old_mounts, dict):
        session._mounts = {}
        for m_tr in old_mounts.values():
            if m_tr is not None and hasattr(m_tr, "close"):
                try:
                    m_tr.close()
                except Exception:  # noqa: BLE001
                    pass
    try:
        old_tr.close()
    except Exception:  # noqa: BLE001
        pass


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


_WARMUP_Epoch = 0


def warmup_client_async(*, keepalive: bool = True) -> bool:
    """后台静默预热嘉信客户端、竞速就近 Akamai 边缘节点并持续 25s 轻量保活，彻底消灭冷握手反弹。"""
    global _WARMUP_STARTED, _WARMUP_Epoch
    with _CLIENT_LOCK:
        if _WARMUP_STARTED:
            return False
        if not ready():
            return False
        _WARMUP_STARTED = True
        _WARMUP_Epoch += 1
        my_epoch = _WARMUP_Epoch

    def _bg() -> None:
        try:
            if not _has_explicit_user_proxy():
                _discover_fastest_schwab_edge_ip()
            cli = client()
            # 极轻量 $0 只读报价预握手，把 TCP + TLS 1.3 + 可能的 Token 续期提前消化在后台
            cli.get_quotes(["SPY"])
        except Exception:  # noqa: BLE001
            pass

        if not keepalive:
            return

        # 低频轻量长连接保活（每 22s 仅在空闲时发一次 99B 轻量请求，占嘉信 120/min 限流不足 2.5%）
        while True:
            time.sleep(_SCHWAB_KEEPALIVE_INTERVAL)
            with _CLIENT_LOCK:
                if not _WARMUP_STARTED or _WARMUP_Epoch != my_epoch:
                    return
                active_cli = _CLIENT
            if active_cli is None:
                continue
            if (time.monotonic() - _LAST_SCHWAB_ACTIVITY_TS) < (_SCHWAB_KEEPALIVE_INTERVAL - 2.0):
                continue
            try:
                active_cli.get_market_hours(["equity"])
            except Exception:  # noqa: BLE001
                pass

    threading.Thread(target=_bg, name="prism-schwab-warmup", daemon=True).start()
    return True


def _current_proxy_map() -> dict[str, str]:
    from quant_system.net.market_proxy import market_proxy
    if pin := market_proxy():
        return {"http": pin, "https": pin}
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
    target = resolve_store_path(path)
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
    target = resolve_store_path(path)
    directory = target.parent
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


SCHWAB_REFRESH_TOKEN_TTL_SEC = 7 * 86400


def save_token(token: dict, *args, **kwargs) -> None:
    path = kwargs.get("store_path")
    raw_token = token.get("token") if isinstance(token, dict) else None
    if not isinstance(raw_token, dict):
        raw_token = token
    if not isinstance(raw_token, dict) or not raw_token.get("access_token"):
        raise SchwabOAuthError("嘉信未返回有效访问令牌")
    now_ts = time.time()
    with _STORE_LOCK:
        value = _read_store(path)
        if not value.get("client_id") or not value.get("client_secret"):
            raise SchwabOAuthError("尚未保存嘉信应用凭据")
        prev_tok = value.get("token")
        prev_raw = prev_tok.get("token") if isinstance(prev_tok, dict) else None
        if not isinstance(prev_raw, dict):
            prev_raw = prev_tok if isinstance(prev_tok, dict) else {}
        prev_rt = str(prev_raw.get("refresh_token") or "")
        new_rt = str(raw_token.get("refresh_token") or "")
        # 仅当首次授权或拿到全新 refresh_token 时重置 7 天签发时间戳
        prev_issued = float(value.get("refresh_token_issued_ts") or 0.0)
        if not prev_issued or (new_rt and new_rt != prev_rt):
            raw_created = token.get("creation_timestamp") if isinstance(token, dict) else None
            try:
                issued_ts = float(raw_created) if raw_created else now_ts
            except (TypeError, ValueError):
                issued_ts = now_ts
            # 若 creation_timestamp 距离当前超过 8 天（极罕见旧数据），取当前时间
            if issued_ts <= 0 or abs(now_ts - issued_ts) > 14 * 86400:
                issued_ts = now_ts
            value["refresh_token_issued_ts"] = round(issued_ts, 3)
            value["refresh_token_expires_ts"] = round(issued_ts + SCHWAB_REFRESH_TOKEN_TTL_SEC, 3)
        value["token"] = token
        _write_store(value, path)


def get_token_health(path: Path | None = None, *, now_ts: float | None = None) -> dict:
    """纯本机检测 Schwab OAuth2 7 天 Refresh Token 剩余寿命（零外网请求）。"""
    store = _read_store(path)
    has_creds = bool(store.get("client_id") and store.get("client_secret"))
    tok = store.get("token")
    raw_token = tok.get("token") if isinstance(tok, dict) else None
    if not isinstance(raw_token, dict):
        raw_token = tok if isinstance(tok, dict) else None
    if not isinstance(raw_token, dict) or not raw_token.get("access_token"):
        return {
            "configured": False,
            "has_credentials": has_creds,
            "status": "unconfigured",
            "hours_remaining": None,
            "expires_utc": "",
            "needs_reauth": False,
            "ttl_days": 7,
        }

    now = float(now_ts) if now_ts is not None else time.time()
    issued_ts = 0.0
    for cand in (
        store.get("refresh_token_issued_ts"),
        tok.get("creation_timestamp") if isinstance(tok, dict) else None,
        raw_token.get("creation_timestamp"),
    ):
        try:
            v = float(cand or 0.0)
            if v > 1_000_000_000:
                issued_ts = v
                break
        except (TypeError, ValueError):
            continue

    expires_ts = 0.0
    try:
        ev = float(store.get("refresh_token_expires_ts") or 0.0)
        if ev > 1_000_000_000:
            expires_ts = ev
    except (TypeError, ValueError):
        expires_ts = 0.0

    if issued_ts <= 0.0:
        eff_path = resolve_store_path(path)
        try:
            if eff_path.is_file():
                issued_ts = float(eff_path.stat().st_mtime)
        except OSError:
            issued_ts = now
    if expires_ts <= 0.0 and issued_ts > 0.0:
        expires_ts = issued_ts + SCHWAB_REFRESH_TOKEN_TTL_SEC

    rem_sec = expires_ts - now
    hours_rem = round(rem_sec / 3600.0, 1)
    from datetime import datetime, timezone

    exp_iso = datetime.fromtimestamp(expires_ts, tz=timezone.utc).isoformat(timespec="seconds") if expires_ts > 0 else ""
    if rem_sec <= 0:
        status = "expired"
        needs_reauth = True
    elif rem_sec <= 24 * 3600:
        status = "expiring_soon"
        needs_reauth = True
    else:
        status = "ok"
        needs_reauth = False

    return {
        "configured": True,
        "has_credentials": has_creds,
        "status": status,
        "hours_remaining": hours_rem,
        "expires_utc": exp_iso,
        "needs_reauth": needs_reauth,
        "ttl_days": 7,
    }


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
    global _CLIENT, _CLIENT_STORE_MTIME_NS, _CLIENT_STORE_PATH, _CLIENT_PROXY_SIG, _CACHED_ACCOUNT_HASH, _WARMUP_STARTED, _WARMUP_Epoch
    with _CLIENT_LOCK:
        old = _CLIENT
        _CLIENT = None
        _CLIENT_STORE_MTIME_NS = None
        _CLIENT_STORE_PATH = None
        _CLIENT_PROXY_SIG = None
        _CACHED_ACCOUNT_HASH = None
        _WARMUP_STARTED = False
        _WARMUP_Epoch += 1
    if old is not None:
        session = getattr(old, "session", None)
        if session is not None and hasattr(session, "close"):
            try:
                session.close()
            except Exception:  # noqa: BLE001
                pass


def _store_mtime_ns() -> int | None:
    try:
        return resolve_store_path().stat().st_mtime_ns
    except OSError:
        return None


def client():
    global _CLIENT, _CLIENT_STORE_MTIME_NS, _CLIENT_STORE_PATH, _CLIENT_PROXY_SIG, _CACHED_ACCOUNT_HASH
    old = None
    with _CLIENT_LOCK:
        store_path_sig = str(resolve_store_path().resolve())
        mtime = _store_mtime_ns()
        proxy_map = _current_proxy_map()
        proxy_sig = tuple(sorted((k, v) for k, v in proxy_map.items() if k in {"http", "https"}))
        if (
            _CLIENT is not None
            and store_path_sig == _CLIENT_STORE_PATH
            and mtime == _CLIENT_STORE_MTIME_NS
            and proxy_sig == _CLIENT_PROXY_SIG
        ):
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
            if current_token == raw_token and proxy_sig == _CLIENT_PROXY_SIG and store_path_sig == _CLIENT_STORE_PATH:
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
        candidate = client_from_access_functions(
            client_id,
            client_secret,
            _read_token,
            save_token,
            enforce_enums=False,
        )
        _install_low_latency_transport(candidate, proxy_map)
        _CLIENT = candidate
        _CLIENT_STORE_MTIME_NS = mtime
        _CLIENT_STORE_PATH = store_path_sig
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


_WEB_OAUTH_LOCK = threading.Lock()
_WEB_OAUTH_SESSIONS: dict[str, tuple[float, str, str, object]] = {}
_WEB_OAUTH_TTL_SEC = 600.0


def begin_web_oauth_session(
    *,
    client_id: str | None = None,
    client_secret: str | None = None,
) -> dict[str, object]:
    """为网页看板或 CLI 启动一次嘉信 OAuth2 浏览器授权会话（10 分钟有效，内存态不落明文）。"""
    import secrets as _secrets

    cid = str(client_id or "").strip()
    csec = str(client_secret or "").strip()
    if cid and csec:
        save_app_credentials(cid, csec)
    elif cid or csec:
        raise SchwabOAuthError("Client ID 与 Client Secret 必须同时填写，或留空以复用已加密保存的凭据")
    else:
        cid, csec = app_credentials()

    try:
        with warnings.catch_warnings():
            warnings.filterwarnings("ignore", category=Warning)
            from schwab import auth
    except ImportError:
        raise SchwabOAuthError("缺少 schwab-py 依赖，请先确认虚拟环境已安装项目依赖") from None

    context = auth.get_auth_context(cid, CALLBACK_URL)
    sid = _secrets.token_urlsafe(18)
    now_mono = time.monotonic()
    with _WEB_OAUTH_LOCK:
        for old_sid in [k for k, v in _WEB_OAUTH_SESSIONS.items() if v[0] <= now_mono]:
            _WEB_OAUTH_SESSIONS.pop(old_sid, None)
        _WEB_OAUTH_SESSIONS[sid] = (now_mono + _WEB_OAUTH_TTL_SEC, cid, csec, context)
    return {
        "ok": True,
        "session_id": sid,
        "authorization_url": str(context.authorization_url),
        "callback_url": CALLBACK_URL,
        "expires_in_sec": int(_WEB_OAUTH_TTL_SEC),
    }


def complete_web_oauth_session(
    *,
    session_id: str,
    callback_url: str,
    verify_connectivity: bool = True,
) -> dict[str, object]:
    """使用嘉信回跳 URL 完成 OAuth2 令牌交换、加密落盘并执行 SPY 只读连通性验证。"""
    sid = str(session_id or "").strip()
    cb_url = str(callback_url or "").strip()
    if not sid:
        raise SchwabOAuthError("缺少 OAuth 会话编号，请先点击「生成并打开嘉信登录页」")
    if not cb_url or "code=" not in cb_url:
        raise SchwabOAuthError("回调网址格式不正确：请完整复制浏览器地址栏跳转后的 https://127.0.0.1/?code=... 链接")

    now_mono = time.monotonic()
    with _WEB_OAUTH_LOCK:
        entry = _WEB_OAUTH_SESSIONS.pop(sid, None)
    if entry is None or entry[0] <= now_mono:
        raise SchwabOAuthError("本次嘉信授权会话已过期（超过 10 分钟），请重新生成登录链接")

    _exp, cid, csec, context = entry
    try:
        with warnings.catch_warnings():
            warnings.filterwarnings("ignore", category=Warning)
            from schwab import auth
    except ImportError:
        raise SchwabOAuthError("缺少 schwab-py 依赖") from None

    try:
        auth.client_from_received_url(
            cid,
            csec,
            context,
            cb_url,
            save_token,
            enforce_enums=False,
        )
    except Exception as err:  # noqa: BLE001
        raise SchwabOAuthError(f"嘉信令牌交换失败（{type(err).__name__}），请确认未重复使用旧回调链接并重试") from None

    reset_client()
    verified = False
    verify_detail = "令牌已加密保存"
    if verify_connectivity:
        try:
            resp = client().session.get(
                "https://api.schwabapi.com/marketdata/v1/pricehistory",
                params={
                    "symbol": "SPY",
                    "periodType": "month",
                    "period": 1,
                    "frequencyType": "daily",
                    "frequency": 1,
                    "needExtendedHoursData": "false",
                },
                headers={"Accept": "application/json"},
                timeout=20,
            )
            if resp.status_code < 400 and (resp.json() or {}).get("candles"):
                verified = True
                verify_detail = f"已加密保存并通过 SPY 只读连通校验（{len((resp.json() or {}).get('candles') or [])} 条日线）"
            else:
                verify_detail = f"令牌已加密保存，但 SPY 连通校验返回 HTTP {resp.status_code}"
        except Exception as v_err:  # noqa: BLE001
            verify_detail = f"令牌已加密保存，SPY 连通探测异常（{type(v_err).__name__}），可稍后点击测试连接"

    return {
        "ok": True,
        "schwab_oauth_ready": ready(),
        "verified": verified,
        "message": verify_detail,
    }
